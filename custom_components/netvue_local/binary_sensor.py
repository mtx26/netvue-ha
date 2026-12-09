"""Problems of a camera: its stream, or the stream Frigate detects on, is unavailable."""

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import QUALITY_SD
from .coordinator import NetvueEntity

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    coordinator = entry.runtime_data
    for subentry_id in coordinator.cameras:
        async_add_entities([
            NetvueCameraUnavailableSensor(coordinator, subentry_id, "unavailable"),
            NetvueDetectionUnavailableSensor(coordinator, subentry_id, "detection"),
        ], config_subentry_id=subentry_id)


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
        if session is not None and session.quality == QUALITY_SD:
            # One SD session serves the main stream and the sub-stream.
            return not self.data.rtsp_available
        if session is None or session.sub_stream is None:
            return None
        return session.sub_stream == "unavailable"
