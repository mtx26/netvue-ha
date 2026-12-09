"""Send the Frigate reviews of the Netvue cameras to the phones chosen on the bridge.

Frigate publishes its reviews on MQTT. The first time a review matches the
bridge's options (cameras, objects, hours, delay between alerts), it goes to
every phone (Home Assistant Companion app) chosen there, with the snapshot
served by the Frigate integration. When Frigate's generative AI describes one of
its objects, the description replaces the text of that notification.
"""

from datetime import datetime, time, timedelta
import json
import logging

from homeassistant.components import mqtt
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util, slugify

from .frigate import frigate_name

_LOGGER = logging.getLogger(__name__)

# Bridge option: notify services of the phones, e.g. "mobile_app_iphone".
CONF_ALERT_PHONES = "alert_phones"
# Bridge options filtering the alerts; empty or absent means no filter.
CONF_ALERT_CAMERAS = "alert_cameras"  # camera subentry ids
CONF_ALERT_OBJECTS = "alert_objects"  # Frigate labels, of any review severity
CONF_ALERT_START = "alert_start"  # "HH:MM:SS", local time
CONF_ALERT_END = "alert_end"
CONF_ALERT_DELAY = "alert_delay"  # minutes between two alerts of a camera
# shortcut: Frigate's default MQTT topic prefix; read it from the Frigate
# integration if someone changes it.
REVIEWS_TOPIC = "frigate/reviews"
DESCRIPTIONS_TOPIC = "frigate/tracked_object_update"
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

    notified: dict[str, dict] = {}  # review id: notification sent
    reviews: dict[str, str] = {}  # Frigate object id: review id notified
    last_sent: dict[str, datetime] = {}

    @callback
    def review_received(message: mqtt.ReceiveMessage) -> None:
        options = entry.options
        if not (phones := options.get(CONF_ALERT_PHONES)):
            return
        if not in_alert_hours(options, dt_util.now().time()):
            return
        if (notification := alert_notification(entry, message.payload)) is None:
            return
        detections = notification.pop("detections")
        review_id, camera = notification["data"]["tag"], notification["data"]["group"]
        if review_id not in notified:
            now = dt_util.utcnow()
            delay = timedelta(minutes=options.get(CONF_ALERT_DELAY) or 0)
            if (last := last_sent.get(camera)) is not None and now - last < delay:
                return
            last_sent[camera] = now
            _remember(notified, review_id, notification)
            _send(hass, entry, phones, notification)
        # Objects may join the review after its notification.
        for object_id in detections:
            _remember(reviews, object_id, review_id)

    @callback
    def description_received(message: mqtt.ReceiveMessage) -> None:
        try:
            update = json.loads(message.payload)
            description = str(update["description"]).strip()
            notification = notified.get(reviews.get(update["id"], ""))
        except (ValueError, KeyError, TypeError, AttributeError):
            return
        phones = entry.options.get(CONF_ALERT_PHONES)
        if update.get("type") != "description" or not description or not notification or not phones:
            return
        # Quietly: the phone already rang for this alert.
        quiet = {"alert_once": True, "push": {"interruption-level": "passive"}}
        _send(hass, entry, phones, {**notification, "message": description,
                                    "data": {**notification["data"], **quiet}})

    entry.async_on_unload(await mqtt.async_subscribe(hass, REVIEWS_TOPIC, review_received))
    entry.async_on_unload(
        await mqtt.async_subscribe(hass, DESCRIPTIONS_TOPIC, description_received))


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


def alert_notification(entry: ConfigEntry, payload: str) -> dict | None:
    """Notification of a review of a Netvue camera matching the bridge's options, else None.

    The ids of the review's Frigate objects are under "detections", to remove before sending.

    Without chosen objects, Frigate's alerts match (a detection matches once
    Frigate promotes it); with chosen objects, any review showing one of them.
    """
    try:
        review = json.loads(payload)
        after = review["after"]
        review_id = after["id"]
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
    # shortcut: a camera renamed in Frigate after being offered gets no alerts.
    titles = {frigate_name(camera): camera.title for camera_id, camera in entry.subentries.items()
              if not chosen or camera_id in chosen}
    if (title := titles.get(after.get("camera"))) is None:
        return None
    notification = {
        "title": title,
        "message": ", ".join(objects) or after.get("camera"),
        "data": {"group": f"frigate-{after.get('camera')}", "tag": review_id},
        "detections": detections,
    }
    if detections:
        notification["data"]["image"] = (
            f"/api/frigate/notifications/{detections[0]}/snapshot.jpg")
    return notification


async def _async_notify(hass: HomeAssistant, phone: str, notification: dict) -> None:
    # A phone removed from Home Assistant must not stop the others.
    try:
        await hass.services.async_call("notify", phone, notification, blocking=True)
    except HomeAssistantError as exc:
        _LOGGER.warning("Frigate alert not sent to %s: %s", phone, exc)
