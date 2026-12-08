"""Loopback API client for the Netvue Bridge session manager."""

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
import math
from typing import NamedTuple
from urllib.parse import quote
from weakref import WeakValueDictionary

from aiohttp import ClientError
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import DOMAIN
from .rtsp import stream_url_from_name, validate_host

API_URL = "http://127.0.0.1:8765/api/v1"
REQUEST_TIMEOUT = 5
DISCOVERY_TIMEOUT = 30


async def async_get_webrtc_config(hass: HomeAssistant) -> dict:
    session = async_get_clientsession(hass)
    try:
        async with asyncio.timeout(REQUEST_TIMEOUT):
            async with session.get(f"{API_URL}/webrtc/config") as response:
                if response.status != 200:
                    raise BridgeError(f"Bridge returned HTTP {response.status}")
                try:
                    data = await response.json()
                except (ValueError, ClientError) as exc:
                    raise BridgeError("Bridge returned invalid settings") from exc
                if not isinstance(data, dict):
                    raise BridgeError("Bridge returned invalid settings")
                return data
    except (ClientError, TimeoutError) as exc:
        raise BridgeError("Cannot read local bridge settings") from exc


async def async_set_webrtc_config(
    hass: HomeAssistant, *, enabled: bool, key_id: str, api_token: str | None = None
) -> None:
    data = {
        "enabled": enabled,
        "key_id": key_id,
    }
    if api_token is not None:
        data["api_token"] = api_token
    session = async_get_clientsession(hass)
    try:
        async with asyncio.timeout(REQUEST_TIMEOUT):
            async with session.put(f"{API_URL}/webrtc/config", json=data) as response:
                if response.status != 200:
                    raise BridgeError(f"Bridge returned HTTP {response.status}")
    except (ClientError, TimeoutError) as exc:
        raise BridgeError("Cannot update local bridge settings") from exc


class BridgeError(Exception):
    """The local bridge could not accept the requested camera session."""


@dataclass(frozen=True)
class CameraMetadata:
    """Optional descriptive data, never used as camera identity or logged."""

    serial_number: str | None = None
    firmware_version: str | None = None
    capabilities: dict[str, bool] = field(default_factory=dict)
    wifi_ssid: str | None = None
    wifi_signal_level: int | None = None


class SessionStatus(NamedTuple):
    state: str
    error: str | None
    metadata: CameraMetadata | None = None
    connection_port: int | None = None
    health: "CameraHealth | None" = None


class CameraHealth(NamedTuple):
    state: str
    last_frame_at: str | None
    reconnection_count: int
    downtime_seconds: float
    last_error: str | None
    # Published frames per second; under 3, keyframes only. Absent from older bridges.
    frame_rate: float = 0.0
    # Received video bitrate (None from older bridges) and published resolution
    # (zero before the first SPS).
    bitrate_kbps: float | None = None
    width: int = 0
    height: int = 0


def _camera_metadata(data) -> CameraMetadata | None:
    """Ignore unknown/invalid optional fields without rejecting an older bridge."""
    if not isinstance(data, dict):
        return None
    serial = data.get("serial_number")
    firmware = data.get("firmware_version")
    ssid = data.get("wifi_ssid")
    signal = data.get("wifi_signal_level")
    capabilities = data.get("capabilities")
    return CameraMetadata(
        serial_number=serial if isinstance(serial, str) and serial else None,
        firmware_version=firmware if isinstance(firmware, str) and firmware else None,
        capabilities={
            key: capabilities[key] for key in ("audio", "flip", "light", "sd_card")
            if isinstance(capabilities, dict) and type(capabilities.get(key)) is bool
        },
        wifi_ssid=ssid if isinstance(ssid, str) else None,
        wifi_signal_level=signal if type(signal) is int else None,
    )


async def async_discover_cameras(hass: HomeAssistant) -> list[str]:
    """Request a discovery scan from the bridge, without starting sessions."""
    session = async_get_clientsession(hass)
    try:
        async with asyncio.timeout(DISCOVERY_TIMEOUT):
            async with session.post(f"{API_URL}/discovery") as response:
                if response.status != 200:
                    raise BridgeError(f"Bridge returned HTTP {response.status}")
                try:
                    data = await response.json()
                except (ValueError, ClientError) as exc:
                    raise BridgeError("Bridge returned invalid discovery JSON") from exc
    except (ClientError, TimeoutError) as exc:
        raise BridgeError("Cannot reach the local bridge manager") from exc

    if not isinstance(data, dict) or not isinstance(data.get("cameras"), list):
        raise BridgeError("Bridge returned invalid discovery results")
    hosts = []
    seen = set()
    for camera in data["cameras"]:
        if not isinstance(camera, dict) or not isinstance(camera.get("host"), str):
            raise BridgeError("Bridge returned invalid discovery results")
        try:
            host = validate_host(camera["host"])
        except ValueError as exc:
            raise BridgeError("Bridge returned invalid discovery results") from exc
        if host not in seen:
            seen.add(host)
            hosts.append(host)
    return hosts


class _CameraState:
    def __init__(self) -> None:
        self.lock = asyncio.Lock()
        self.generation = 0
        self.delete_uncertain = False
        self.add_uncertain = False


def _camera_state(hass: HomeAssistant, host: str) -> _CameraState:
    states = hass.data.setdefault(f"{DOMAIN}_camera_states", WeakValueDictionary())
    state = states.get(host)
    if state is None:
        state = states[host] = _CameraState()
    return state


def _retain_uncertain_state(hass: HomeAssistant, host: str, state: _CameraState) -> None:
    uncertain = hass.data.setdefault(f"{DOMAIN}_uncertain_camera_states", {})
    if state.add_uncertain or state.delete_uncertain:
        uncertain[host] = state
    else:
        uncertain.pop(host, None)


async def _camera_response(response, host: str, stream_name: str) -> SessionStatus:
    try:
        data = await response.json()
    except (ValueError, ClientError) as exc:
        raise BridgeError("Bridge returned invalid camera JSON") from exc
    if (not isinstance(data, dict) or data.get("host") != host
            or data.get("stream_name") != stream_name
            or data.get("rtsp_url") != stream_url_from_name(stream_name)
            or data.get("state") not in ("supervising", "stopping", "stopped", "failed")
            or ("error" in data and not isinstance(data["error"], str))):
        raise BridgeError("Bridge returned inconsistent camera settings")
    port = data.get("connection_port")
    health = data.get("health")
    if health is not None:
        if not isinstance(health, dict):
            raise BridgeError("Bridge returned invalid camera health")
        frame_rate, bitrate = health.get("frame_rate", 0.0), health.get("bitrate_kbps")
        width, height = health.get("width", 0), health.get("height", 0)
        if (health.get("state") not in (
                    "connected", "degraded", "reconnecting", "unavailable", "recovered"
                )
                or (health.get("last_frame_at") is not None
                    and not isinstance(health["last_frame_at"], str))
                or type(health.get("reconnection_count")) is not int
                or health["reconnection_count"] < 0
                or type(health.get("downtime_seconds")) not in (int, float)
                or not math.isfinite(health["downtime_seconds"])
                or health["downtime_seconds"] < 0
                or (health.get("last_error") is not None
                    and not isinstance(health["last_error"], str))
                or any(type(value) not in (int, float) or not math.isfinite(value) or value < 0
                       for value in (frame_rate, 0 if bitrate is None else bitrate))
                or any(type(value) is not int or value < 0 for value in (width, height))):
            raise BridgeError("Bridge returned invalid camera health")
        health = CameraHealth(
            health["state"], health.get("last_frame_at"), health["reconnection_count"],
            health["downtime_seconds"], health.get("last_error"), float(frame_rate),
            None if bitrate is None else float(bitrate), width, height,
        )
    return SessionStatus(
        data["state"], data.get("error"), _camera_metadata(data.get("metadata")),
        port if type(port) is int and 1 <= port <= 65535 else None, health,
    )


class ManagedCamera:
    """Reconcile one HA entry, without restarting an existing manager entry."""

    def __init__(
        self, hass: HomeAssistant, host: str, stream_name: str,
        on_added: Callable[[], None] | None = None,
    ) -> None:
        self.hass = hass
        self.host = host
        self.stream_name = stream_name
        self._on_added = on_added
        self._state = _camera_state(hass, host)
        self._state.generation += 1
        self._generation = self._state.generation

    async def async_reconcile(self) -> SessionStatus | None:
        state = self._state
        async with state.lock:
            if self._generation != state.generation:
                return
            if state.add_uncertain:
                raise BridgeError("Camera creation outcome is uncertain; manual recovery required")
            session = async_get_clientsession(self.hass)
            try:
                async with asyncio.timeout(REQUEST_TIMEOUT):
                    async with session.get(
                        f"{API_URL}/cameras/{quote(self.host, safe='.')}"
                    ) as response:
                        if response.status == 200:
                            return await _camera_response(response, self.host, self.stream_name)
                        if response.status != 404:
                            raise BridgeError(f"Bridge returned HTTP {response.status}")
                    if state.delete_uncertain:
                        raise BridgeError("Camera deletion outcome is uncertain; retry removal")
                    # A newer coordinator may replace this entry while GET is in flight.
                    if self._generation != state.generation:
                        return
                    state.add_uncertain = True
                    _retain_uncertain_state(self.hass, self.host, state)
                    async with session.post(
                        f"{API_URL}/cameras",
                        json={"host": self.host, "stream_name": self.stream_name},
                    ) as response:
                        if response.status not in (200, 202):
                            if response.status in (400, 409, 503):
                                # These responses are issued before insertion.
                                state.add_uncertain = False
                                _retain_uncertain_state(self.hass, self.host, state)
                            raise BridgeError(f"Bridge returned HTTP {response.status}")
                        result = await _camera_response(response, self.host, self.stream_name)
                        state.add_uncertain = False
                        _retain_uncertain_state(self.hass, self.host, state)
                        if self._on_added is not None:
                            self._on_added()
                        return result
            except (ClientError, TimeoutError) as exc:
                raise BridgeError("Cannot reach the local bridge manager") from exc

    async def async_start(self) -> SessionStatus:
        state = self._state
        async with state.lock:
            if self._generation != state.generation:
                raise BridgeError("Camera entry has been removed or replaced")
            if state.add_uncertain or state.delete_uncertain:
                raise BridgeError("Camera operation outcome is uncertain; manual recovery required")
            session = async_get_clientsession(self.hass)
            try:
                async with asyncio.timeout(REQUEST_TIMEOUT):
                    async with session.post(
                        f"{API_URL}/cameras/{quote(self.host, safe='.')}/start"
                    ) as response:
                        if response.status not in (200, 202):
                            raise BridgeError(f"Bridge returned HTTP {response.status}")
                        return await _camera_response(response, self.host, self.stream_name)
            except (ClientError, TimeoutError) as exc:
                raise BridgeError("Cannot reach the local bridge manager") from exc


async def async_stop_camera(hass: HomeAssistant, host: str) -> None:
    state = _camera_state(hass, host)
    async with state.lock:
        if state.add_uncertain:
            raise BridgeError("Camera creation outcome is uncertain; manual recovery required")
        state.delete_uncertain = True
        _retain_uncertain_state(hass, host, state)
        session = async_get_clientsession(hass)
        try:
            async with asyncio.timeout(REQUEST_TIMEOUT):
                async with session.delete(
                    f"{API_URL}/cameras/{quote(host, safe='.')}"
                ) as response:
                    if response.status not in (200, 404):
                        raise BridgeError(f"Bridge returned HTTP {response.status}")
        except (ClientError, TimeoutError) as exc:
            raise BridgeError("Cannot reach the local bridge manager") from exc
        state.delete_uncertain = False
        _retain_uncertain_state(hass, host, state)
        state.generation += 1
