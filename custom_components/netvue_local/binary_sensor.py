"""RTSP publisher availability, not camera connection status."""

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import NetvueEntity

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    coordinator = entry.runtime_data
    for subentry_id in coordinator.cameras:
        async_add_entities([
            NetvueStreamSensor(coordinator, subentry_id, "rtsp"),
            NetvueCameraUnavailableSensor(coordinator, subentry_id, "unavailable"),
            NetvueDetectionUnavailableSensor(coordinator, subentry_id, "detection"),
        ], config_subentry_id=subentry_id)


class NetvueStreamSensor(NetvueEntity, BinarySensorEntity):
    _attr_translation_key = "rtsp_available"

    @property
    def is_on(self) -> bool | None:
        return self.data.rtsp_available if self.data is not None else None


class NetvueCameraUnavailableSensor(NetvueEntity, BinarySensorEntity):
    """A problem entity suitable for Home Assistant alert automations."""

    _attr_translation_key = "camera_unavailable"
    _attr_device_class = BinarySensorDeviceClass.PROBLEM

    @property
    def is_on(self) -> bool | None:
        return not self.data.rtsp_available if self.data is not None else None


class NetvueDetectionUnavailableSensor(NetvueEntity, BinarySensorEntity):
    """The SD sub-stream Frigate detects on is down while the main stream may play."""

    _attr_translation_key = "detection_unavailable"
    _attr_device_class = BinarySensorDeviceClass.PROBLEM

    @property
    def is_on(self) -> bool | None:
        # No session while the bridge itself is unreachable.
        session = self.data.session if self.data is not None else None
        if session is None or session.sub_stream is None:
            return None
        return session.sub_stream == "unavailable"
