"""Send the Frigate reviews of the Netvue cameras to the phones chosen on the bridge.

Frigate publishes its reviews on MQTT. The first time a review matches the
bridge's options (cameras, objects, hours, delay between alerts), it goes to
every phone (Home Assistant Companion app) chosen there, with the snapshot
served by the Frigate integration.
"""

from collections import deque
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

    # Reviews already notified, so that their updates are not; enough for the
    # reviews in progress at once.
    notified: deque[str] = deque(maxlen=100)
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
        review_id, camera = notification["data"]["tag"], notification["data"]["group"]
        now = dt_util.utcnow()
        delay = timedelta(minutes=options.get(CONF_ALERT_DELAY) or 0)
        last = last_sent.get(camera)
        if review_id in notified or (last is not None and now - last < delay):
            return
        notified.append(review_id)
        last_sent[camera] = now
        for phone in phones:
            entry.async_create_background_task(
                hass, _async_notify(hass, phone, notification), f"{phone} alert")

    entry.async_on_unload(await mqtt.async_subscribe(hass, REVIEWS_TOPIC, review_received))


def in_alert_hours(options: dict, now: time) -> bool:
    """Whether `now` is within the alert hours; a range may span midnight."""
    start, end = options.get(CONF_ALERT_START), options.get(CONF_ALERT_END)
    if not start or not end or start == end:
        return True
    start, end = time.fromisoformat(start), time.fromisoformat(end)
    return start <= now < end if start < end else (now >= start or now < end)


def alert_notification(entry: ConfigEntry, payload: str) -> dict | None:
    """Notification of a review of a Netvue camera matching the bridge's options, else None.

    Without chosen objects, Frigate's alerts match (a detection matches once
    Frigate promotes it); with chosen objects, any review showing one of them.
    """
    try:
        review = json.loads(payload)
        after = review["after"]
        review_id = after["id"]
        data = after.get("data") or {}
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
    }
    if detections := data.get("detections"):
        notification["data"]["image"] = (
            f"/api/frigate/notifications/{detections[0]}/snapshot.jpg")
    return notification


async def _async_notify(hass: HomeAssistant, phone: str, notification: dict) -> None:
    # A phone removed from Home Assistant must not stop the others.
    try:
        await hass.services.async_call("notify", phone, notification, blocking=True)
    except HomeAssistantError as exc:
        _LOGGER.warning("Frigate alert not sent to %s: %s", phone, exc)
