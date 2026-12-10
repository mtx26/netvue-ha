"""Send the Frigate reviews of the Netvue cameras to the phones chosen on the bridge.

Frigate publishes its reviews on MQTT. The first time a review matches the
bridge's options (cameras, objects, hours, delay between alerts), it goes to
every phone (Home Assistant Companion app) chosen there, with the snapshot
served by the Frigate integration. When Frigate's generative AI describes an
object of a Netvue camera, the description goes to Home Assistant's logbook, on
the camera, and replaces the text of the object's notification. A person's
alert can wait for its description; if the AI sees nobody, it is not sent, or
withdrawn. Touching a notification opens the chosen page, or the alert's clip.
A camera whose stream stays down is notified too, then its return.
"""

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

from .const import DOMAIN
from .frigate import async_follow_renames, frigate_name

_LOGGER = logging.getLogger(__name__)

# Bridge option: notify services of the phones, e.g. "mobile_app_iphone".
CONF_ALERT_PHONES = "alert_phones"
# Bridge options filtering the alerts; empty or absent means no filter.
CONF_ALERT_CAMERAS = "alert_cameras"  # camera subentry ids
CONF_ALERT_OBJECTS = "alert_objects"  # Frigate labels, of any review severity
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
DESCRIPTIONS_TOPIC = "frigate/tracked_object_update"
AVAILABLE_TOPIC = "frigate/available"
# How Frigate's person prompt starts a description showing a parcel (docs/frigate.md).
DELIVERY = "Livraison"
# How it answers when no person is visible: the detection was a false positive.
NOBODY = "Aucune personne"
# A camera down this long is notified; a reconnection usually takes less.
OFFLINE_AFTER = timedelta(minutes=5)
OFFLINE_MESSAGES = {
    "en": ("Camera offline", "Camera back online"),
    "fr": ("Caméra hors ligne", "Caméra de nouveau en ligne"),
}
# Reviews and objects remembered for their descriptions; enough for the
# reviews in progress at once.
REMEMBERED = 100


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

    alerts: dict[str, dict] = {}  # review id: its notification, sent or waiting for the AI
    rang: dict[str, bool] = {}  # reviews whose notification is on the phones
    waiting: dict[str, CALLBACK_TYPE] = {}  # review id: cancels its sending without the AI
    reviews: dict[str, str] = {}  # Frigate object id: review id of an alert
    seen: dict[str, tuple[list[str], datetime]] = {}  # review id: its objects, last seen
    people_only: dict[str, bool] = {}  # alerts showing only people
    nobody: dict[str, bool] = {}  # objects in which the AI saw nobody
    false: dict[str, bool] = {}  # alerts in whose people the AI saw nobody
    delivered: dict[str, bool] = {}  # tags of the notifications that rang for a delivery

    @callback
    def send(review_id: str, notification: dict) -> None:
        """Send an alert's notification to the phones, ending its wait for the AI."""
        if (cancel := waiting.pop(review_id, None)) is not None:
            cancel()
        if phones := entry.options.get(CONF_ALERT_PHONES):
            _send(hass, entry, phones, notification)
        _remember(rang, review_id, True)

    @callback
    def review_received(message: mqtt.ReceiveMessage) -> None:
        options = entry.options
        if not options.get(CONF_ALERT_PHONES):
            return
        if not in_alert_hours(options, dt_util.now().time()) and not (
                options.get(CONF_ALERT_AWAY) and nobody_home(hass)):
            return
        if (notification := alert_notification(entry, message.payload)) is None:
            return
        kinds = notification.pop("objects") or [""]
        review_id = notification["data"]["tag"]
        # Objects may join the review after its notification.
        for object_id in notification.pop("detections"):
            _remember(reviews, object_id, review_id)
        if set(kinds) != {"person"}:
            people_only.pop(review_id, None)
            # Another object: the AI's answer about people no longer decides.
            if review_id in waiting or false.pop(review_id, None):
                send(review_id, alerts.get(review_id, notification))
        elif review_id in false:
            return  # a person the AI sees brings it back
        now = dt_util.utcnow()
        delay = timedelta(minutes=options.get(CONF_ALERT_DELAY) or 0)
        # Sent if one of its objects was not seen within the delay, by any camera:
        # an activity that goes on gives a single alert. False alerts do not count.
        calm = any(all(kind not in objects or now - last >= delay
                       for objects, last in seen.values()) for kind in kinds)
        _remember(seen, review_id, (kinds, now))
        if review_id in alerts or not calm:
            return
        _remember(alerts, review_id, notification)
        if set(kinds) == {"person"}:
            _remember(people_only, review_id, True)
            if wait := options.get(CONF_ALERT_AI_WAIT):
                # Sent without the AI's description if it does not come in time.
                waiting[review_id] = async_call_later(
                    hass, wait, callback(lambda _now: send(review_id, notification)))
                return
        send(review_id, notification)

    @callback
    def description_received(message: mqtt.ReceiveMessage) -> None:
        try:
            update = json.loads(message.payload)
            description = str(update["description"]).strip()
            object_id = str(update["id"])
            camera = netvue_cameras(entry).get(update.get("camera"))
        except (ValueError, KeyError, TypeError, AttributeError):
            return
        if update.get("type") != "description" or not description or camera is None:
            return
        camera_id, subentry = camera
        tag = reviews.get(object_id, object_id)
        if description.rstrip(" .") == NOBODY:
            _remember(nobody, object_id, True)
            # A false alert only if it shows people alone, and the AI saw none in any.
            if tag not in people_only or not all(
                    seen_id in nobody for seen_id, review_id in reviews.items() if review_id == tag):
                return
            _remember(false, tag, True)
            seen.pop(tag, None)
            if (cancel := waiting.pop(tag, None)) is not None:
                cancel()
            elif rang.pop(tag, None) and (phones := entry.options.get(CONF_ALERT_PHONES)):
                _send(hass, entry, phones, {"message": "clear_notification",
                                            "data": {"tag": tag}})
            return
        logbook.async_log_entry(hass, subentry.title, description, DOMAIN,
                                _camera_entity(hass, entry, camera_id))
        false.pop(tag, None)
        if not entry.options.get(CONF_ALERT_PHONES):
            return
        notification = alerts.get(tag)
        delivery = description.startswith(DELIVERY) and tag not in delivered
        if notification is None:
            chosen = entry.options.get(CONF_ALERT_CAMERAS)
            if not delivery or (chosen and camera_id not in chosen):
                return
            # A delivery is sent even when the hours, presence or delay held its alert back.
            notification = {"title": subentry.title, "data": {
                "group": f"frigate-{update['camera']}", "tag": tag,
                "image": f"/api/frigate/notifications/{object_id}/snapshot.jpg",
                **_tap(entry, update["camera"], object_id)}}
            _remember(alerts, tag, notification)
        if delivery:
            _remember(delivered, tag, True)
        quiet = {}
        if tag in rang and not delivery:
            # Quietly: the phone already rang for this alert.
            quiet = {"alert_once": True, "push": {"interruption-level": "passive"}}
        send(tag, {**notification, "message": description,
                   "data": {**notification["data"], **quiet}})

    @callback
    def frigate_available(message: mqtt.ReceiveMessage) -> None:
        # Renaming a camera in Frigate restarts it; the retained message also
        # covers a rename while Home Assistant was stopped.
        if message.payload == "online":
            # In the background: unloading the entry cancels its retries.
            entry.async_create_background_task(hass, async_follow_renames(hass, entry),
                                               f"{DOMAIN}_frigate_names")

    entry.async_on_unload(lambda: [cancel() for cancel in waiting.values()])
    entry.async_on_unload(await mqtt.async_subscribe(hass, AVAILABLE_TOPIC, frigate_available))
    entry.async_on_unload(await mqtt.async_subscribe(hass, REVIEWS_TOPIC, review_received))
    entry.async_on_unload(
        await mqtt.async_subscribe(hass, DESCRIPTIONS_TOPIC, description_received))


def setup_offline_alerts(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Notify the chosen phones when a camera's stream stays down, then when it is back."""
    coordinator = entry.runtime_data
    down_since: dict[str, datetime] = {}
    notified: set[str] = set()
    offline, online = OFFLINE_MESSAGES.get(hass.config.language.split("-")[0],
                                           OFFLINE_MESSAGES["en"])

    @callback
    def cameras_updated() -> None:
        now = dt_util.utcnow()
        options = entry.options
        phones = options.get(CONF_ALERT_PHONES)
        chosen = options.get(CONF_ALERT_CAMERAS)
        for camera_id, data in (coordinator.data or {}).items():
            if data.rtsp_available:
                down_since.pop(camera_id, None)
                message, quiet = online, {"push": {"interruption-level": "passive"}}
                if camera_id not in notified:
                    continue
                notified.discard(camera_id)
            else:
                since = down_since.setdefault(camera_id, now)
                if camera_id in notified or now - since < OFFLINE_AFTER:
                    continue
                notified.add(camera_id)
                message, quiet = offline, {}
            if phones and (not chosen or camera_id in chosen):
                _send(hass, entry, phones, {
                    "title": entry.subentries[camera_id].title, "message": message,
                    "data": {"tag": f"netvue-offline-{camera_id}", **quiet}})

    entry.async_on_unload(coordinator.async_add_listener(cameras_updated))


def netvue_cameras(entry: ConfigEntry) -> dict[str, tuple[str, ConfigSubentry]]:
    """Subentry id and subentry of each Netvue camera, by its name in Frigate."""
    # shortcut: a camera renamed in Frigate after being offered is not recognised.
    return {frigate_name(camera): (camera_id, camera)
            for camera_id, camera in entry.subentries.items()}


def _camera_entity(hass: HomeAssistant, entry: ConfigEntry, camera_id: str) -> str | None:
    registry = er.async_get(hass)
    return next((entity.entity_id
                 for entity in er.async_entries_for_config_entry(registry, entry.entry_id)
                 if entity.domain == "camera" and entity.config_subentry_id == camera_id), None)


def _remember(memory: dict, key: str, value) -> None:
    memory[key] = value
    if len(memory) > REMEMBERED:
        del memory[next(iter(memory))]


def _send(hass: HomeAssistant, entry: ConfigEntry, phones: list[str], notification: dict) -> None:
    # The same tag replaces the notification already on the phone.
    for phone in phones:
        entry.async_create_background_task(
            hass, _async_notify(hass, phone, notification), f"{phone} alert")


def in_alert_hours(options: dict, now: time) -> bool:
    """Whether `now` is within the alert hours; a range may span midnight."""
    start, end = options.get(CONF_ALERT_START), options.get(CONF_ALERT_END)
    if not start or not end or start == end:
        return True
    start, end = time.fromisoformat(start), time.fromisoformat(end)
    return start <= now < end if start < end else (now >= start or now < end)


def nobody_home(hass: HomeAssistant) -> bool:
    """Whether no person is in the home zone; unknown counts as nobody, to alert."""
    home = hass.states.get("zone.home")
    return home is None or home.state in ("0", STATE_UNKNOWN, STATE_UNAVAILABLE)


def alert_notification(entry: ConfigEntry, payload: str) -> dict | None:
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
    title = camera[1].title
    notification = {
        "title": title,
        "message": ", ".join(objects) or frigate_camera,
        "data": {"group": f"frigate-{frigate_camera}", "tag": review_id},
        "detections": detections,
        # Only the chosen objects decide the delay and the wait for the AI.
        "objects": [name for name in objects if not wanted or name in wanted],
    }
    if detections:
        notification["data"]["image"] = (
            f"/api/frigate/notifications/{detections[0]}/snapshot.jpg")
        notification["data"].update(_tap(entry, frigate_camera, detections[0]))
    return notification


def _tap(entry: ConfigEntry, frigate_camera: str, object_id: str) -> dict:
    """What touching the notification opens, on iOS (url) and Android (clickAction)."""
    page = entry.options.get(CONF_ALERT_URL) or ALERT_URL_CLIP
    if page == ALERT_URL_CLIP:
        url = f"/api/frigate/notifications/{object_id}/{frigate_camera}/clip.mp4"
    else:
        url = (page if "?" in page else page + CARD_QUERY).replace("{camera}", frigate_camera)
    return {"url": url, "clickAction": url}


async def _async_notify(hass: HomeAssistant, phone: str, notification: dict) -> None:
    # A phone removed from Home Assistant must not stop the others.
    try:
        await hass.services.async_call("notify", phone, notification, blocking=True)
    except HomeAssistantError as exc:
        _LOGGER.warning("Frigate alert not sent to %s: %s", phone, exc)
