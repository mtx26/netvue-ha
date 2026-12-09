"""Send each Frigate alert of a Netvue camera to the phones chosen on the bridge.

Frigate publishes its reviews on MQTT. A new alert of a Netvue camera, or a
detection promoted to an alert, goes to every phone (Home Assistant Companion
app) chosen in the bridge's options, with the snapshot served by the Frigate
integration.
"""

import json
import logging

from homeassistant.components import mqtt
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import slugify

from .frigate import frigate_name

_LOGGER = logging.getLogger(__name__)

# Bridge option: notify services of the phones, e.g. "mobile_app_iphone".
CONF_ALERT_PHONES = "alert_phones"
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

    @callback
    def review_received(message: mqtt.ReceiveMessage) -> None:
        if not (phones := entry.options.get(CONF_ALERT_PHONES)):
            return
        if (notification := alert_notification(entry, message.payload)) is None:
            return
        for phone in phones:
            entry.async_create_background_task(
                hass, _async_notify(hass, phone, notification), f"{phone} alert")

    entry.async_on_unload(await mqtt.async_subscribe(hass, REVIEWS_TOPIC, review_received))


def alert_notification(entry: ConfigEntry, payload: str) -> dict | None:
    """Notification of a new or promoted alert of a Netvue camera, None for any other review."""
    try:
        review = json.loads(payload)
        after = review["after"]
        data = after.get("data") or {}
        # Frigate promotes a detection to an alert with an update.
        alert = after.get("severity") == "alert" and (
            review.get("type") == "new"
            or (review.get("type") == "update" and review["before"].get("severity") != "alert"))
    except (ValueError, KeyError, TypeError, AttributeError):
        return None
    if not alert:
        return None
    # shortcut: a camera renamed in Frigate after being offered gets no alerts.
    titles = {frigate_name(camera): camera.title for camera in entry.subentries.values()}
    if (title := titles.get(after.get("camera"))) is None:
        return None
    # Frigate marks objects confirmed by a second model with "-verified".
    objects = dict.fromkeys(str(name).removesuffix("-verified")
                            for name in data.get("objects") or [])
    notification = {
        "title": title,
        "message": ", ".join(objects) or after.get("camera"),
        "data": {"group": f"frigate-{after.get('camera')}", "tag": after.get("id")},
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
