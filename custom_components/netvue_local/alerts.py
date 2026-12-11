"""Send the Frigate reviews of the Netvue cameras to the phones chosen on the bridge.

Frigate publishes its reviews on MQTT. The first time a review matches the
bridge's options (cameras, objects, hours, delay between alerts), it goes to
every phone (Home Assistant Companion app) chosen there, with the snapshot
served by the Frigate integration. When Frigate's generative AI describes an
object of a Netvue camera, the description goes to Home Assistant's logbook, on
the camera, and replaces the text of the object's notification. A person's
alert can wait for its description. The AI answers in JSON (docs/frigate.md),
its verdict on an object in the field named after the object's label (Frigate
publishes the labels apart): when it sees none of an alert's people, the alert
is not sent, or withdrawn; a delivery rings even when its alert was held back.
Touching a notification opens the chosen page, or the alert's clip. Frigate
keeps the AI's verdict, phones or not: an object the AI does not see gets a sub
label (FALSE_ALERT_LABELS), removed if a later description sees it, so that a
dashboard can hide its clips.
A camera whose stream stays down is notified too, then its return.
"""

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta
import json
import logging

from homeassistant.components import logbook, mqtt
from homeassistant.config_entries import ConfigEntry, ConfigSubentry
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_call_later
from homeassistant.util import dt as dt_util, slugify

from .const import CONF_ALERT_OBJECTS, DOMAIN
from .coordinator import camera_name
from .frigate import async_set_sub_label, async_sync_frigate, frigate_name

_LOGGER = logging.getLogger(__name__)

# Bridge option: notify services of the phones, e.g. "mobile_app_iphone".
CONF_ALERT_PHONES = "alert_phones"
# Bridge options filtering the alerts, with CONF_ALERT_OBJECTS; empty or absent
# means no filter.
CONF_ALERT_CAMERAS = "alert_cameras"  # camera subentry ids
CONF_ALERT_START = "alert_start"  # "HH:MM:SS", local time
CONF_ALERT_END = "alert_end"
# Outside the hours, alerts are sent too while nobody is home.
CONF_ALERT_AWAY = "alert_away"
CONF_ALERT_DELAY = "alert_delay"  # minutes between two alerts of an object, any camera
# Seconds an alert showing only people waits for the AI's description.
CONF_ALERT_AI_WAIT = "alert_ai_wait"
# Page opened by touching a notification: the alert's clip, a dashboard, or a
# typed page where "{camera}" stands for the camera's name in Frigate.
CONF_ALERT_URL = "alert_url"
ALERT_URL_CLIP = "clip"
# Added to a dashboard: an Advanced Camera Card there shows the camera's latest
# review (Frigate's camera entity); other dashboards ignore it.
CARD_QUERY = ("?advanced-camera-card-action.camera_select=camera.{camera}"
              "&advanced-camera-card-action.review")
# shortcut: Frigate's default MQTT topic prefix; read it from the Frigate
# integration if someone changes it.
REVIEWS_TOPIC = "frigate/reviews"
EVENTS_TOPIC = "frigate/events"
DESCRIPTIONS_TOPIC = "frigate/tracked_object_update"
AVAILABLE_TOPIC = "frigate/available"
# A camera down this long is notified; a reconnection usually takes less.
OFFLINE_AFTER = timedelta(minutes=5)
OFFLINE_MESSAGES = {
    "en": ("Camera offline", "Camera back online"),
    "fr": ("Caméra hors ligne", "Caméra de nouveau en ligne"),
}
# Starts a delivery's text: it may ring outside the hours, and its phrase need not say why.
DELIVERY_LABELS = {"en": "Delivery: ", "fr": "Livraison : "}
# Frigate sub label of an object the AI does not see; a dashboard filters on it.
FALSE_ALERT_LABELS = {"en": "false alarm", "fr": "fausse alerte"}
# Outages of the cameras, kept while Home Assistant runs: reloading the entry
# neither notifies one again nor forgets to notify its end.
OFFLINE_DATA = f"{DOMAIN}_offline"
# Reviews remembered for the delay and the descriptions, described objects, and
# labels of the objects of every Frigate camera, by arrival; enough for those in
# progress at once.
REMEMBERED = 100


@dataclass
class _Review:
    """A Frigate review of a Netvue camera, or an object described outside one."""

    objects: set[str] = field(default_factory=set)  # its Frigate object ids
    kinds: list[str] = field(default_factory=list)  # chosen labels, for the delay
    seen: datetime | None = None  # last received; None once the AI found it false
    notification: dict | None = None  # sent or waiting for the AI; None if held back
    people_only: bool = False  # notified while showing only people
    wait: CALLBACK_TYPE | None = None  # cancels its sending without the AI
    rang: bool = False  # its notification is on the phones
    false: bool = False  # the AI saw nobody in its people
    delivered: bool = False  # rang for a delivery

    def stop_waiting(self) -> bool:
        """Cancel the sending without the AI; whether it was waiting."""
        if self.wait is None:
            return False
        self.wait()
        self.wait = None
        return True


def available_phones(hass: HomeAssistant) -> dict[str, str]:
    """Notify service of each Companion app, with the phone's name."""
    services = hass.services.async_services_for_domain("notify")
    phones = {
        f"mobile_app_{slugify(entry.data.get('device_name', ''))}": entry.title
        for entry in hass.config_entries.async_entries("mobile_app")
    }
    return {service: name for service, name in phones.items() if service in services}


async def async_setup_alerts(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Listen to Frigate's reviews while the entry is loaded, if MQTT is set up."""
    if not await mqtt.async_wait_for_mqtt_client(hass):
        if entry.options.get(CONF_ALERT_PHONES):
            _LOGGER.warning("Frigate alerts are not sent: the MQTT integration is not set up")
        return

    reviews: dict[str, _Review] = {}  # by notification tag (review id), oldest first
    # Labels of the Frigate objects by id, oldest first, from Frigate's messages
    # about them: its descriptions do not carry them.
    labels: dict[str, str] = {}
    # Described objects by Frigate id, oldest first: whether the AI saw them in one
    # of their descriptions.
    object_seen: dict[str, bool] = {}
    # Frigate gets the sub labels in the order of the descriptions.
    labelling = asyncio.Lock()

    async def label(object_id: str, sub_label: str) -> None:
        async with labelling:
            await async_set_sub_label(hass, object_id, sub_label)

    def remembered(tag: str) -> _Review:
        if (review := reviews.get(tag)) is None:
            review = reviews[tag] = _Review()
            if len(reviews) > REMEMBERED:
                del reviews[next(iter(reviews))]
        return review

    @callback
    def send(review: _Review, notification: dict) -> None:
        review.stop_waiting()
        _send(hass, entry, notification)
        review.rang = True

    @callback
    def review_received(message: mqtt.ReceiveMessage) -> None:
        options = entry.options
        if not options.get(CONF_ALERT_PHONES) or not (
                in_alert_hours(options, dt_util.now().time())
                or (options.get(CONF_ALERT_AWAY) and nobody_home(hass))):
            return
        if (notification := alert_notification(hass, entry, message.payload)) is None:
            return
        kinds = notification.pop("objects") or [""]
        review = remembered(notification["data"]["tag"])
        # Objects may join the review after its notification.
        review.objects.update(notification.pop("detections"))
        if kinds != ["person"]:
            review.people_only = False
            # Another object: the AI's answer about people no longer decides.
            if review.wait or review.false:
                review.false = False
                send(review, review.notification)
        elif review.false:
            return  # a person the AI sees brings it back
        now = dt_util.utcnow()
        delay = timedelta(minutes=options.get(CONF_ALERT_DELAY) or 0)
        # Sent if one of its objects was not seen within the delay, by any camera:
        # an activity that goes on gives a single alert. False alerts do not count.
        calm = any(all(kind not in other.kinds or now - other.seen >= delay
                       for other in reviews.values() if other.seen) for kind in kinds)
        review.kinds, review.seen = kinds, now
        if review.notification is not None or not calm:
            return
        review.notification = notification
        if kinds == ["person"]:
            review.people_only = True
            if wait := options.get(CONF_ALERT_AI_WAIT):
                # Sent without the AI's description if it does not come in time.
                review.wait = async_call_later(
                    hass, wait, callback(lambda _now: send(review, notification)))
                return
        send(review, notification)

    @callback
    def object_received(message: mqtt.ReceiveMessage) -> None:
        try:
            after = json.loads(message.payload)["after"]
            labels[str(after["id"])] = str(after["label"])
        except (ValueError, KeyError, TypeError):
            return
        if len(labels) > REMEMBERED:
            del labels[next(iter(labels))]

    @callback
    def description_received(message: mqtt.ReceiveMessage) -> None:
        try:
            update = json.loads(message.payload)
            object_id = str(update["id"])
            description, seen, delivery = read_description(str(update["description"]),
                                                           labels.get(object_id))
            camera = netvue_cameras(entry).get(update.get("camera"))
        except (ValueError, KeyError, TypeError, AttributeError):
            return
        if update.get("type") != "description" or camera is None or (seen and not description):
            return
        camera_id, subentry = camera
        before = object_seen.get(object_id)
        if (before is None and not seen) or (before is False and seen):
            sub_label = "" if seen else _in_language(hass, FALSE_ALERT_LABELS)
            entry.async_create_background_task(
                hass, label(object_id, sub_label), f"{DOMAIN}_sub_label")
        # An object the AI saw once stays, for the label and the alerts.
        object_seen[object_id] = bool(before) or seen
        if len(object_seen) > REMEMBERED:
            del object_seen[next(iter(object_seen))]
        tag = next((tag for tag, review in reversed(reviews.items())
                    if object_id in review.objects), object_id)
        review = reviews.get(tag)
        if not seen:
            if review is None:
                return
            # A false alert only if it shows people alone, and the AI saw none of them
            # (an object of unknown label may be one).
            if review.people_only and not any(
                    object_seen.get(shown, True) for shown in review.objects
                    if labels.get(shown, "person") == "person"):
                review.false, review.seen = True, None
                if not review.stop_waiting() and review.rang:
                    review.rang = False
                    _send(hass, entry, {"message": "clear_notification", "data": {"tag": tag}})
            return
        if delivery:
            description = _in_language(hass, DELIVERY_LABELS) + description
        logbook.async_log_entry(hass, camera_name(hass, entry, camera_id, subentry.title),
                                description, DOMAIN,
                                _camera_entity(hass, entry, camera_id))
        # Only its people decide an alert of people alone.
        if review is not None and review.people_only and labels.get(object_id, "person") != "person":
            return
        if review is not None:
            review.false = False
        if not entry.options.get(CONF_ALERT_PHONES):
            return
        delivery = delivery and not (review and review.delivered)
        if review is None or review.notification is None:
            chosen = entry.options.get(CONF_ALERT_CAMERAS)
            if not delivery or (chosen and camera_id not in chosen):
                return
            # A delivery is sent even when the hours, presence or delay held its alert back.
            review = remembered(tag)
            review.notification = _notification(
                entry, camera_name(hass, entry, camera_id, subentry.title), update["camera"],
                tag, object_id)
        review.delivered |= delivery
        # Quietly when the phone already rang for this alert, unless for a delivery.
        quiet = ({"alert_once": True, "push": {"interruption-level": "passive"}}
                 if review.rang and not delivery else {})
        send(review, {**review.notification, "message": description,
                      "data": {**review.notification["data"], **quiet}})

    @callback
    def frigate_available(message: mqtt.ReceiveMessage) -> None:
        # Renaming a camera in Frigate restarts it; the retained message also
        # covers a rename while Home Assistant was stopped, and each load of the
        # entry.
        if message.payload == "online":
            # In the background: unloading the entry cancels its retries.
            entry.async_create_background_task(hass, async_sync_frigate(hass, entry),
                                               f"{DOMAIN}_frigate_sync")

    chosen = entry.options.get(CONF_ALERT_OBJECTS)

    async def options_updated(hass: HomeAssistant, entry: ConfigEntry) -> None:
        # Saved without reloading the entry: the objects Frigate's AI checks follow.
        nonlocal chosen
        if (objects := entry.options.get(CONF_ALERT_OBJECTS)) != chosen:
            chosen = objects
            entry.async_create_background_task(hass, async_sync_frigate(hass, entry),
                                               f"{DOMAIN}_frigate_sync")

    @callback
    def cancel_waits() -> None:
        for review in reviews.values():
            review.stop_waiting()

    entry.async_on_unload(cancel_waits)
    entry.async_on_unload(entry.add_update_listener(options_updated))
    entry.async_on_unload(await mqtt.async_subscribe(hass, AVAILABLE_TOPIC, frigate_available))
    entry.async_on_unload(await mqtt.async_subscribe(hass, REVIEWS_TOPIC, review_received))
    entry.async_on_unload(await mqtt.async_subscribe(hass, EVENTS_TOPIC, object_received))
    entry.async_on_unload(
        await mqtt.async_subscribe(hass, DESCRIPTIONS_TOPIC, description_received))


def setup_offline_alerts(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Notify the chosen phones when a camera's stream stays down, then when it is back."""
    coordinator = entry.runtime_data
    down_since, notified = hass.data.setdefault(OFFLINE_DATA, ({}, set()))
    offline, online = _in_language(hass, OFFLINE_MESSAGES)

    @callback
    def cameras_updated() -> None:
        now = dt_util.utcnow()
        chosen = entry.options.get(CONF_ALERT_CAMERAS)
        for camera_id, data in (coordinator.data or {}).items():
            if data.rtsp_available:
                down_since.pop(camera_id, None)
                if camera_id not in notified:
                    continue
                notified.discard(camera_id)
                message, quiet = online, {"push": {"interruption-level": "passive"}}
            else:
                since = down_since.setdefault(camera_id, now)
                if camera_id in notified or now - since < OFFLINE_AFTER:
                    continue
                notified.add(camera_id)
                message, quiet = offline, {}
            if not chosen or camera_id in chosen:
                _send(hass, entry, {
                    "title": camera_name(hass, entry, camera_id, coordinator.cameras[camera_id].title),
                    "message": message,
                    "data": {"tag": f"netvue-offline-{camera_id}", **quiet}})

    entry.async_on_unload(coordinator.async_add_listener(cameras_updated))


def netvue_cameras(entry: ConfigEntry) -> dict[str, tuple[str, ConfigSubentry]]:
    """Subentry id and subentry of each Netvue camera, by its name in Frigate."""
    return {frigate_name(camera): (camera_id, camera)
            for camera_id, camera in entry.subentries.items()}


def _camera_entity(hass: HomeAssistant, entry: ConfigEntry, camera_id: str) -> str | None:
    registry = er.async_get(hass)
    return next((entity.entity_id
                 for entity in er.async_entries_for_config_entry(registry, entry.entry_id)
                 if entity.domain == "camera" and entity.config_subentry_id == camera_id), None)


def _in_language(hass: HomeAssistant, texts: dict):
    """The texts in Home Assistant's language, else in English."""
    return texts.get(hass.config.language.split("-")[0], texts["en"])


def _send(hass: HomeAssistant, entry: ConfigEntry, notification: dict) -> None:
    """Send to every chosen phone; the same tag replaces the notification already there."""
    for phone in entry.options.get(CONF_ALERT_PHONES) or []:
        entry.async_create_background_task(
            hass, _async_notify(hass, phone, notification), f"{phone} alert")


def in_alert_hours(options: dict, now: time) -> bool:
    """Whether `now` is within the alert hours; a range may span midnight."""
    start, end = options.get(CONF_ALERT_START), options.get(CONF_ALERT_END)
    if not start or not end or start == end:
        return True
    start, end = time.fromisoformat(start), time.fromisoformat(end)
    return start <= now < end if start < end else (now >= start or now < end)


def read_description(raw: str, label: str | None) -> tuple[str, bool, bool]:
    """Text, object seen and delivery of a Frigate description: Gemini's JSON answer
    (docs/frigate.md), else plain text with neither flag.

    The verdict on the object is the field named after its label ("person" for a
    person); without it, or for an unknown label, the object counts as seen. Only
    real booleans count: a doubt never withdraws an alert nor rings for a
    delivery, and a delivery is never withdrawn.
    """
    try:
        answer = json.loads(raw)
    except ValueError:
        answer = None
    if not isinstance(answer, dict) or not isinstance(answer.get("description"), str):
        return raw.strip(), True, False
    delivery = answer.get("delivery") is True
    return answer["description"].strip(), answer.get(label) is not False or delivery, delivery


def nobody_home(hass: HomeAssistant) -> bool:
    """Whether no person is in the home zone; unknown counts as nobody, to alert."""
    home = hass.states.get("zone.home")
    return home is None or home.state in ("0", STATE_UNKNOWN, STATE_UNAVAILABLE)


def alert_notification(hass: HomeAssistant, entry: ConfigEntry, payload: str) -> dict | None:
    """Notification of a review of a Netvue camera matching the bridge's options, else None.

    The ids of the review's Frigate objects are under "detections", and the labels of
    those among the chosen objects under "objects", to remove before sending.

    Without chosen objects, Frigate's alerts match (a detection matches once
    Frigate promotes it); with chosen objects, any review showing one of them.
    """
    try:
        review = json.loads(payload)
        after = review["after"]
        review_id = str(after["id"])
        frigate_camera = str(after.get("camera"))
        data = after.get("data") or {}
        detections = [str(object_id) for object_id in data.get("detections") or []]
        # Frigate marks objects confirmed by a second model with "-verified".
        objects = dict.fromkeys(str(name).removesuffix("-verified")
                                for name in data.get("objects") or [])
    except (ValueError, KeyError, TypeError, AttributeError):
        return None
    if review.get("type") not in ("new", "update"):
        return None
    if wanted := entry.options.get(CONF_ALERT_OBJECTS):
        matches = not objects.keys().isdisjoint(wanted)
    else:
        matches = after.get("severity") == "alert"
    if not matches:
        return None
    chosen = entry.options.get(CONF_ALERT_CAMERAS)
    camera = netvue_cameras(entry).get(frigate_camera)
    if camera is None or (chosen and camera[0] not in chosen):
        return None
    return {
        **_notification(entry, camera_name(hass, entry, camera[0], camera[1].title),
                        frigate_camera, review_id,
                        next(iter(detections), None)),
        "message": ", ".join(objects) or frigate_camera,
        "detections": detections,
        # Only the chosen objects decide the delay and the wait for the AI.
        "objects": [name for name in objects if not wanted or name in wanted],
    }


def _notification(entry: ConfigEntry, title: str, frigate_camera: str, tag: str,
                  object_id: str | None) -> dict:
    """Notification with the object's snapshot and the page touching it opens."""
    data = {"group": f"frigate-{frigate_camera}", "tag": tag}
    if object_id is not None:
        page = entry.options.get(CONF_ALERT_URL) or ALERT_URL_CLIP
        if page == ALERT_URL_CLIP:
            url = f"/api/frigate/notifications/{object_id}/{frigate_camera}/clip.mp4"
        else:
            url = (page if "?" in page else page + CARD_QUERY).replace("{camera}", frigate_camera)
        # url on iOS, clickAction on Android.
        data |= {"image": f"/api/frigate/notifications/{object_id}/snapshot.jpg",
                 "url": url, "clickAction": url}
    return {"title": title, "data": data}


async def _async_notify(hass: HomeAssistant, phone: str, notification: dict) -> None:
    # A phone removed from Home Assistant must not stop the others.
    try:
        await hass.services.async_call("notify", phone, notification, blocking=True)
    except HomeAssistantError as exc:
        _LOGGER.warning("Frigate alert not sent to %s: %s", phone, exc)
