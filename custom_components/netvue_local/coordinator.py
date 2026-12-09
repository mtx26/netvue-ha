"""One coordinator per bridge: it applies the configured cameras and polls them."""

import asyncio
from datetime import timedelta
import logging
from typing import NamedTuple

from homeassistant.config_entries import ConfigEntry, ConfigSubentry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity, DataUpdateCoordinator

from .bridge_api import (
    BridgeError, CameraMetadata, SessionStatus, async_add_camera, async_delete_camera,
    async_get_cameras, async_set_turn, parse_camera,
)
from .const import (
    CONF_HOST, CONF_QUALITY, CONF_TURN_API_TOKEN, CONF_TURN_KEY_ID, DOMAIN, QUALITY_HD,
    SUBENTRY_CAMERA, UPDATE_INTERVAL,
)
from .rtsp import async_probe_stream, stream_url_for_host
from .turn import UNAVAILABLE, TurnCredentials, async_get_turn_credentials

_LOGGER = logging.getLogger(__name__)


class CameraData(NamedTuple):
    session: SessionStatus | None
    rtsp_available: bool
    manager_error: str | None = None


def entry_settings(entry: ConfigEntry) -> tuple:
    """What a reload applies: TURN and the cameras, not Frigate's bookkeeping."""
    return dict(entry.data), {
        subentry_id: (subentry.title, subentry.data[CONF_HOST], camera_quality(subentry))
        for subentry_id, subentry in entry.subentries.items()
    }


def camera_quality(subentry: ConfigSubentry) -> str:
    return subentry.data.get(CONF_QUALITY, QUALITY_HD)


async def async_apply_turn(hass: HomeAssistant, entry: ConfigEntry) -> None:
    await async_set_turn(
        hass, entry.data.get(CONF_TURN_KEY_ID, ""), entry.data.get(CONF_TURN_API_TOKEN, ""))


class NetvueCoordinator(DataUpdateCoordinator[dict[str, CameraData]]):
    """Home Assistant is the source of truth: the bridge keeps nothing on disk.

    Each update adds the configured cameras missing from the bridge (all of them
    after a bridge restart, which also lost TURN) or there in another quality,
    stops the bridge sessions of
    cameras no longer configured, then probes every RTSP stream. A failed
    session is reported, never restarted implicitly.
    """

    config_entry: ConfigEntry

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        super().__init__(hass, _LOGGER, name=DOMAIN, config_entry=entry,
                         update_interval=timedelta(seconds=UPDATE_INTERVAL))
        # Camera subentry id -> IPv4 address.
        self.cameras = {
            subentry_id: subentry.data[CONF_HOST]
            for subentry_id, subentry in entry.subentries.items()
            if subentry.subentry_type == SUBENTRY_CAMERA
        }
        self.settings = entry_settings(entry)
        self.turn: TurnCredentials | None = None
        self._device_metadata: dict[str, dict[str, str]] = {}
        self._bridge_error: str | None = None
        self._turn_unavailable = False

    def device_info(self, subentry_id: str) -> DeviceInfo:
        return DeviceInfo(
            identifiers={(DOMAIN, subentry_id)},
            name=self.config_entry.subentries[subentry_id].title, manufacturer="Netvue",
            **self._device_metadata.get(subentry_id, {}),
        )

    def _update_device_metadata(self, subentry_id: str, metadata: CameraMetadata) -> None:
        # Missing fields are unknown, not a request to erase last known registry data.
        known = self._device_metadata.setdefault(subentry_id, {})
        if metadata.serial_number is not None:
            known["serial_number"] = metadata.serial_number
        if metadata.firmware_version is not None:
            known["sw_version"] = metadata.firmware_version
        registry = dr.async_get(self.hass)
        device = registry.async_get_device_by_identifier(
            (DOMAIN, subentry_id), self.config_entry.entry_id)
        if device is not None:
            changes = {key: value for key, value in known.items()
                       if getattr(device, key) != value}
            if changes:
                registry.async_update_device(device.id, **changes)

    async def _async_reconcile(
        self, bridge: dict[str, dict]
    ) -> tuple[dict[str, SessionStatus], dict[str, str]]:
        for host in bridge.keys() - set(self.cameras.values()):
            try:
                await async_delete_camera(self.hass, host)
            except BridgeError as exc:
                _LOGGER.warning("Unable to stop the session of a removed camera: %s", exc)
        sessions: dict[str, SessionStatus] = {}
        errors: dict[str, str] = {}
        added = False
        for subentry_id, host in self.cameras.items():
            quality = camera_quality(self.config_entry.subentries[subentry_id])
            try:
                if host in bridge and (session := parse_camera(bridge[host], host)).quality == quality:
                    sessions[subentry_id] = session
                else:
                    if host in bridge:
                        # The bridge keeps a camera's quality: a new one is a new session.
                        await async_delete_camera(self.hass, host)
                    sessions[subentry_id] = await async_add_camera(self.hass, host, quality)
                    added = True
            except BridgeError as exc:
                errors[subentry_id] = str(exc)
                _LOGGER.warning("Unable to start the bridge session of %s: %s",
                                self.config_entry.subentries[subentry_id].title, exc)
        if added:
            # A missing camera means a new or restarted bridge, which has no TURN.
            try:
                await async_apply_turn(self.hass, self.config_entry)
            except BridgeError as exc:
                _LOGGER.warning("Unable to restore the TURN settings on the bridge: %s", exc)
        return sessions, errors

    async def _async_update_turn(self) -> None:
        try:
            turn = await async_get_turn_credentials(self.hass)
        except BridgeError:
            turn = UNAVAILABLE
        if turn is None or turn.usable():
            if self._turn_unavailable and turn is not None:
                _LOGGER.info("Netvue TURN credentials are available again")
            self.turn, self._turn_unavailable = turn, False
        elif not self._turn_unavailable:
            # Credentials still valid stay offered until they expire.
            _LOGGER.warning("Netvue TURN credentials are unavailable; only direct WebRTC may work")
            self._turn_unavailable = True

    async def _async_update_data(self) -> dict[str, CameraData]:
        sessions: dict[str, SessionStatus] = {}
        errors: dict[str, str] = {}
        try:
            bridge = await async_get_cameras(self.hass)
        except BridgeError as exc:
            errors = dict.fromkeys(self.cameras, str(exc))
            if self._bridge_error is None:
                _LOGGER.warning("Netvue bridge unavailable: %s", exc)
            self._bridge_error = str(exc)
        else:
            if self._bridge_error is not None:
                _LOGGER.info("Netvue bridge available again")
            self._bridge_error = None
            sessions, errors = await self._async_reconcile(bridge)
            await self._async_update_turn()
        # The RTSP probe does not need the bridge API: a live stream stays visible.
        streams = await asyncio.gather(*(
            async_probe_stream(stream_url_for_host(host)) for host in self.cameras.values()))
        data = {}
        for (subentry_id, _host), rtsp_available in zip(self.cameras.items(), streams):
            session = sessions.get(subentry_id)
            if session is not None and session.metadata is not None:
                self._update_device_metadata(subentry_id, session.metadata)
            data[subentry_id] = CameraData(session, rtsp_available, errors.get(subentry_id))
        return data


class NetvueEntity(CoordinatorEntity[NetvueCoordinator]):
    """An entity of one camera; its unique id keeps the pre-0.6 scheme."""

    _attr_has_entity_name = True

    def __init__(
        self, coordinator: NetvueCoordinator, subentry_id: str, key: str | None = None
    ) -> None:
        super().__init__(coordinator)
        self.subentry_id = subentry_id
        self.host = coordinator.cameras[subentry_id]
        self._attr_unique_id = subentry_id if key is None else f"{subentry_id}_{key}"

    @property
    def device_info(self) -> DeviceInfo:
        return self.coordinator.device_info(self.subentry_id)

    @property
    def data(self) -> CameraData | None:
        return (self.coordinator.data or {}).get(self.subentry_id)
