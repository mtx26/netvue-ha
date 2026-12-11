"""One coordinator per bridge: it applies the configured cameras and polls them."""

import asyncio
from datetime import timedelta
import logging
import time
from typing import NamedTuple

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, issue_registry as ir
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity, DataUpdateCoordinator

from .bridge_api import (
    BRIDGE_REVISION, BridgeError, CameraMetadata, SessionStatus, async_add_camera,
    async_delete_camera, async_discover_cameras, async_get_status, async_set_turn, parse_camera,
)
from .const import (
    BRIDGE_TITLE, CONF_HOST, CONF_QUALITY, CONF_SERIAL, CONF_STREAM_NAME, CONF_TURN_API_TOKEN,
    CONF_TURN_KEY_ID, DOMAIN, QUALITY_HD, QUALITY_SD, UPDATE_INTERVAL,
)
from .rtsp import async_probe_stream, stream_url_from_name
from .turn import UNAVAILABLE, TurnCredentials, async_get_turn_credentials

_LOGGER = logging.getLogger(__name__)

ISSUE_BRIDGE_OUTDATED = "bridge_outdated"
# Seconds between two LAN searches for cameras no longer at their address.
SEARCH_INTERVAL = 300


class CameraData(NamedTuple):
    session: SessionStatus | None
    rtsp_available: bool
    manager_error: str | None = None


class CameraSettings(NamedTuple):
    title: str
    host: str
    quality: str
    stream_name: str


def entry_settings(entry: ConfigEntry) -> tuple[dict, dict[str, CameraSettings]]:
    """What a reload applies: TURN and the cameras, not Frigate's bookkeeping."""
    return dict(entry.data), {
        subentry_id: CameraSettings(subentry.title, subentry.data[CONF_HOST],
                                    subentry.data.get(CONF_QUALITY, QUALITY_HD),
                                    subentry.data[CONF_STREAM_NAME])
        for subentry_id, subentry in entry.subentries.items()
    }


def camera_name(hass: HomeAssistant, entry: ConfigEntry, camera_id: str, title: str) -> str:
    """The camera's name in Home Assistant: its device's, if renamed there, else its title."""
    device = dr.async_get(hass).async_get_device_by_identifier((DOMAIN, camera_id), entry.entry_id)
    return (device.name_by_user if device else None) or title


async def async_apply_turn(hass: HomeAssistant, entry: ConfigEntry) -> None:
    await async_set_turn(
        hass, entry.data.get(CONF_TURN_KEY_ID, ""), entry.data.get(CONF_TURN_API_TOKEN, ""))


class NetvueCoordinator(DataUpdateCoordinator[dict[str, CameraData]]):
    """Home Assistant is the source of truth for the bridge's cameras and TURN.

    The bridge restarts the cameras it saved, but keeps TURN in memory only.
    Each update adds the configured cameras missing from the bridge or there in
    another quality, stops the bridge sessions of cameras no longer configured,
    sends TURN again to a bridge without it, then probes every RTSP stream. A
    failed session is only reported: the bridge retries it itself.

    A camera is known by the serial number the bridge reads from it. One that
    no longer answers at its address, or where another camera answers, is
    searched for on the LAN, and its address follows it; its stream keeps its
    name, so Frigate keeps reading it.
    """

    config_entry: ConfigEntry

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        super().__init__(hass, _LOGGER, name=DOMAIN, config_entry=entry,
                         update_interval=timedelta(seconds=UPDATE_INTERVAL))
        self.settings = entry_settings(entry)
        # By camera subentry id, as loaded: a camera removed since stays until the
        # reload its removal schedules.
        self.cameras = self.settings[1]
        self.turn: TurnCredentials | None = None
        self.bridge_version: str | None = None
        # The bridge's own device, which the camera devices are linked to.
        self.bridge_identifier = (DOMAIN, f"{entry.entry_id}_bridge")
        self.bridge_device_id: str | None = None
        self._device_metadata: dict[str, dict[str, str]] = {}
        self._bridge_error: str | None = None
        self._turn_unavailable = False
        # TURN sent again since the bridge last had it: a refusing bridge is not
        # asked again.
        self._turn_resent = False
        self._next_search = 0.0

    @property
    def bridge_connected(self) -> bool:
        """The last read of the bridge API succeeded."""
        return self._bridge_error is None

    def device_info(self, subentry_id: str) -> DeviceInfo:
        return DeviceInfo(
            identifiers={(DOMAIN, subentry_id)},
            name=self.cameras[subentry_id].title, manufacturer="Netvue",
            via_device_id=self.bridge_device_id,
            **self._device_metadata.get(subentry_id, {}),
        )

    async def _async_setup(self) -> None:
        # Before the camera entities: their devices link to it.
        self.bridge_device_id = dr.async_get(self.hass).async_get_or_create(
            config_entry_id=self.config_entry.entry_id,
            identifiers={self.bridge_identifier},
            name=BRIDGE_TITLE, manufacturer="Netvue Local",
        ).id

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
        wanted = {camera.host: camera for camera in self.cameras.values()}
        # The bridge keeps a camera's stream and quality: other ones are a new
        # session. Stale sessions go first, freeing their stream for another address.
        for host, current in list(bridge.items()):
            camera = wanted.get(host)
            if camera is not None and current.get("stream_name") == camera.stream_name and (
                    QUALITY_SD if current.get("quality") == QUALITY_SD else QUALITY_HD
            ) == camera.quality:
                continue
            try:
                await async_delete_camera(self.hass, host)
                del bridge[host]
            except BridgeError as exc:
                _LOGGER.warning("Unable to stop a bridge session no longer wanted: %s", exc)
        sessions: dict[str, SessionStatus] = {}
        errors: dict[str, str] = {}
        for subentry_id, (title, host, quality, stream_name) in self.cameras.items():
            try:
                sessions[subentry_id] = (
                    parse_camera(bridge[host], host, stream_name) if host in bridge
                    else await async_add_camera(self.hass, host, stream_name, quality))
            except BridgeError as exc:
                errors[subentry_id] = str(exc)
                _LOGGER.warning("Unable to start the bridge session of %s: %s", title, exc)
        return sessions, errors

    def _lost_cameras(self, sessions: dict[str, SessionStatus]) -> set[str]:
        """Store each camera's serial number once known; return the cameras no
        longer at their address: unreachable there, or another camera answers."""
        lost = set()
        for subentry_id, session in sessions.items():
            if (subentry := self.config_entry.subentries.get(subentry_id)) is None:
                continue
            known = subentry.data.get(CONF_SERIAL)
            seen = session.metadata.serial_number if session.metadata else None
            if known is None:
                if seen is not None:
                    self.hass.config_entries.async_update_subentry(
                        self.config_entry, subentry, data={**subentry.data, CONF_SERIAL: seen})
            elif seen not in (None, known) or (
                    session.state == "supervising" and session.health is not None
                    and session.health.state == "unavailable"):
                lost.add(subentry_id)
        return lost

    async def _async_follow(self, lost: set[str]) -> None:
        """Give each lost camera the address the LAN search finds it at, if free."""
        if not lost or time.monotonic() < self._next_search:
            return
        self._next_search = time.monotonic() + SEARCH_INTERVAL
        try:
            found = await async_discover_cameras(self.hass)
        except BridgeError as exc:
            _LOGGER.debug("LAN search for cameras that moved failed: %s", exc)
            return
        at = {serial: host for host, serial in found.items() if serial}
        cameras = self.config_entry.subentries
        moves: dict[str, str] = {}
        for subentry_id in lost:
            subentry = cameras.get(subentry_id)
            # Reconfigured during the search, a camera has no serial number yet.
            host = subentry and at.get(subentry.data.get(CONF_SERIAL))
            if host and host != subentry.data[CONF_HOST] and host not in moves.values():
                moves[subentry_id] = host
        # An address still used by a camera that stays is not taken.
        while blocked := {subentry_id for subentry_id, host in moves.items()
                          if any(camera.data[CONF_HOST] == host
                                 for other, camera in cameras.items() if other not in moves)}:
            for subentry_id in blocked:
                del moves[subentry_id]
        manager = self.hass.config_entries
        # Addresses are unique ids: freed first, for cameras that swapped them.
        for subentry_id in moves:
            manager.async_update_subentry(self.config_entry, cameras[subentry_id], unique_id=None)
        for subentry_id, host in moves.items():
            subentry = cameras[subentry_id]
            _LOGGER.warning("Camera %s found at a new address, %s; following it", subentry.title, host)
            # The entry reloads: the bridge session moves, the stream keeps its name.
            manager.async_update_subentry(self.config_entry, subentry, unique_id=host,
                                          data={**subentry.data, CONF_HOST: host})

    async def _async_update_turn(self) -> None:
        try:
            turn = await async_get_turn_credentials(self.hass)
            if turn is not None:
                self._turn_resent = False
            elif self.config_entry.data.get(CONF_TURN_API_TOKEN) and not self._turn_resent:
                _LOGGER.info("The Netvue bridge has lost its TURN settings; sending them again")
                try:
                    await async_apply_turn(self.hass, self.config_entry)
                except BridgeError as exc:
                    # A refusal is not repeated; an unreachable bridge is retried.
                    self._turn_resent = exc.status is not None and exc.status < 500
                    raise
                self._turn_resent = True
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
        lost: set[str] = set()
        try:
            status = await async_get_status(self.hass)
        except BridgeError as exc:
            errors = dict.fromkeys(self.cameras, str(exc))
            if self._bridge_error is None:
                _LOGGER.warning("Netvue bridge unavailable: %s", exc)
            self._bridge_error = str(exc)
        else:
            if self._bridge_error is not None:
                _LOGGER.info("Netvue bridge available again")
            self._bridge_error = None
            self.bridge_version = status.version
            # Written only when it changes; an unreachable bridge keeps the last one.
            dr.async_get(self.hass).async_update_device(
                self.bridge_device_id, sw_version=status.version)
            if (status.revision or 0) < BRIDGE_REVISION:
                ir.async_create_issue(
                    self.hass, DOMAIN, ISSUE_BRIDGE_OUTDATED,
                    config_entry_id=self.config_entry.entry_id, is_fixable=False,
                    severity=ir.IssueSeverity.WARNING, translation_key=ISSUE_BRIDGE_OUTDATED)
            else:
                ir.async_delete_issue(self.hass, DOMAIN, ISSUE_BRIDGE_OUTDATED)
            sessions, errors = await self._async_reconcile(status.cameras)
            lost = self._lost_cameras(sessions)
            await self._async_update_turn()
            await self._async_follow(lost)
        # The RTSP probe does not need the bridge API: a live stream stays visible.
        streams = await asyncio.gather(*(
            async_probe_stream(stream_url_from_name(camera.stream_name))
            for camera in self.cameras.values()))
        data = {}
        for subentry_id, rtsp_available in zip(self.cameras, streams):
            session = sessions.get(subentry_id)
            # A device keeps the data of its own camera, not of one at its address.
            if session is not None and session.metadata is not None and subentry_id not in lost:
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
        self.camera = coordinator.cameras[subentry_id]
        self._attr_unique_id = subentry_id if key is None else f"{subentry_id}_{key}"

    @property
    def device_info(self) -> DeviceInfo:
        return self.coordinator.device_info(self.subentry_id)

    @property
    def data(self) -> CameraData | None:
        return (self.coordinator.data or {}).get(self.subentry_id)
