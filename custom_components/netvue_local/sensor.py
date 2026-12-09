"""Session status reported by the local Go bridge."""

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory, UnitOfDataRate
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .bridge_api import CameraHealth
from .coordinator import CameraData, NetvueEntity

PARALLEL_UPDATES = 0


_DIAGNOSTIC_OPTIONS = [
    "healthy",
    "degraded",
    "reconnecting",
    "connection_unavailable",
    "recovered",
    "stream_unavailable",
    "bridge_unavailable",
    "authentication_failed",
    "connection_failed",
    "publication_failed",
    "protocol_error",
    "video_interrupted",
    "session_stopping",
    "session_stopped",
    "session_failed",
    "session_unknown",
]


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    coordinator = entry.runtime_data
    for subentry_id in coordinator.cameras:
        async_add_entities([
            NetvueSessionSensor(coordinator, subentry_id, "session"),
            NetvueDiagnosticSensor(coordinator, subentry_id, "diagnostic"),
            NetvueFrameRateSensor(coordinator, subentry_id, "frame_rate"),
            NetvueBitrateSensor(coordinator, subentry_id, "bitrate"),
            NetvueResolutionSensor(coordinator, subentry_id, "resolution"),
        ], config_subentry_id=subentry_id)


class NetvueSessionSensor(NetvueEntity, SensorEntity):
    _attr_translation_key = "session"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_options = ["supervising", "stopping", "stopped", "failed"]

    @property
    def available(self) -> bool:
        return super().available and self.data is not None and self.data.session is not None

    @property
    def native_value(self) -> str | None:
        data = self.data
        return data.session.state if data and data.session else None

    @property
    def extra_state_attributes(self) -> dict[str, str]:
        data = self.data
        if data and data.session and data.session.error:
            return {"error": data.session.error}
        return {}


class NetvueDiagnosticSensor(NetvueEntity, SensorEntity):
    """Translate bridge/session status into a concise, actionable diagnosis."""

    _attr_translation_key = "diagnostic"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_options = _DIAGNOSTIC_OPTIONS
    # Change at every poll: recording them would store a state every 30 s.
    _unrecorded_attributes = frozenset({"last_frame_at", "downtime_seconds"})

    @property
    def available(self) -> bool:
        return super().available and self.data is not None

    @property
    def native_value(self) -> str | None:
        data = self.data
        return _diagnostic_state(data) if data is not None else None

    @property
    def extra_state_attributes(self) -> dict[str, object]:
        data = self.data
        if data is None:
            return {}
        attributes: dict[str, object] = {}
        if data.session:
            if (health := data.session.health) is not None:
                attributes.update({
                    "connection_state": health.state,
                    "last_frame_at": health.last_frame_at,
                    "reconnection_count": health.reconnection_count,
                    "downtime_seconds": health.downtime_seconds,
                    "last_error": health.last_error,
                })
            if data.session.connection_port is not None:
                attributes["connection_port"] = data.session.connection_port
            if (metadata := data.session.metadata) is not None:
                if metadata.wifi_ssid is not None:
                    attributes["wifi_ssid"] = metadata.wifi_ssid
                if metadata.wifi_signal_level is not None:
                    attributes["wifi_signal_level"] = metadata.wifi_signal_level
                if metadata.capabilities:
                    attributes["capabilities"] = metadata.capabilities
        if data.manager_error:
            attributes["details"] = data.manager_error
        elif data.session and data.session.error:
            attributes["details"] = data.session.error
        return attributes


class _VideoSensor(NetvueEntity, SensorEntity):
    """Main stream measurement from the bridge health; unavailable without it."""

    @property
    def _health(self) -> CameraHealth | None:
        data = self.data
        return data.session.health if data and data.session else None

    @property
    def available(self) -> bool:
        return super().available and self._health is not None


class NetvueFrameRateSensor(_VideoSensor):
    _attr_translation_key = "frame_rate"
    _attr_native_unit_of_measurement = "fps"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 1

    @property
    def native_value(self) -> float | None:
        return self._health.frame_rate if self._health else None


class NetvueBitrateSensor(_VideoSensor):
    _attr_translation_key = "bitrate"
    _attr_device_class = SensorDeviceClass.DATA_RATE
    _attr_native_unit_of_measurement = UnitOfDataRate.KILOBITS_PER_SECOND
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 0

    @property
    def available(self) -> bool:
        return super().available and self._health.bitrate_kbps is not None

    @property
    def native_value(self) -> float | None:
        return self._health.bitrate_kbps if self._health else None


class NetvueResolutionSensor(_VideoSensor):
    _attr_translation_key = "resolution"

    @property
    def available(self) -> bool:
        return super().available and self._health.width > 0

    @property
    def native_value(self) -> str | None:
        health = self._health
        return f"{health.width}×{health.height}" if health else None


def _diagnostic_state(data: CameraData) -> str:
    if data.manager_error:
        return "bridge_unavailable"
    session = data.session
    if session is None:
        return "session_unknown"
    if session.state == "stopping":
        return "session_stopping"
    if session.state == "stopped":
        return "session_stopped"
    if session.state == "failed":
        error = (session.error or "").casefold()
        if "authentication rejected" in error:
            return "authentication_failed"
        if "connection error" in error:
            return "connection_failed"
        if "publication failed" in error or "video publication" in error:
            return "publication_failed"
        if ("invalid" in error and ("protocol" in error or "h.264" in error
                                   or "netvue" in error)
                or "unsupported netvue" in error):
            return "protocol_error"
        if "not ready" in error or "interrupted" in error:
            return "video_interrupted"
        return "session_failed"
    if session.health is not None:
        state = session.health.state
        if state in ("degraded", "reconnecting", "recovered"):
            return state
        if state == "unavailable":
            return "connection_unavailable"
    if not data.rtsp_available:
        return "stream_unavailable"
    return "healthy"

