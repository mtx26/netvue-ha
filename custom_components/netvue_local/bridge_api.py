"""Client of the Netvue Bridge's loopback API.

Adding and deleting a camera are idempotent on the bridge; the coordinator
reconciles the bridge with the configured cameras at each update, so a lost or
late request is corrected at the next one.
"""

import asyncio
from dataclasses import dataclass
import math
from typing import Any, NamedTuple
from urllib.parse import quote

from aiohttp import ClientError
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import QUALITY_HD, QUALITY_SD
from .rtsp import stream_url_from_name, validate_host

API_URL = "http://127.0.0.1:8765/api/v1"
# Revision of the bridge's code (status "revision") this integration was written
# with: the bridge raises it with every change, and CI keeps both equal.
BRIDGE_REVISION = 1
REQUEST_TIMEOUT = 5
DISCOVERY_TIMEOUT = 30


class BridgeError(Exception):
    """The bridge is unreachable, refused the request or answered unexpectedly."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class CameraMetadata:
    """Optional descriptive data, never used as camera identity or logged."""

    serial_number: str | None
    firmware_version: str | None
    capabilities: dict[str, bool]
    wifi_ssid: str | None


class CameraHealth(NamedTuple):
    state: str
    last_frame_at: str | None
    reconnection_count: int
    downtime_seconds: float
    last_error: str | None
    # Published frames per second; under 3, keyframes only.
    frame_rate: float = 0.0
    # Received video bitrate (None from older bridges) and published resolution
    # (zero before the first SPS).
    bitrate_kbps: float | None = None
    width: int = 0
    height: int = 0


class SessionStatus(NamedTuple):
    state: str
    error: str | None
    metadata: CameraMetadata | None = None
    connection_port: int | None = None
    health: CameraHealth | None = None
    # SD stream Frigate detects on: connecting, connected or unavailable; None
    # when the bridge runs without it (or predates it), or serves it from an
    # SD main stream.
    sub_stream: str | None = None
    quality: str = QUALITY_HD


async def async_request(
    hass: HomeAssistant, method: str, path: str, *,
    ok: tuple[int, ...] = (200,), timeout: float = REQUEST_TIMEOUT, **kwargs,
) -> tuple[int, Any]:
    """Return the status and JSON body (None without one) of an accepted response."""
    session = async_get_clientsession(hass)
    try:
        async with asyncio.timeout(timeout):
            async with session.request(method, f"{API_URL}/{path}", **kwargs) as response:
                if response.status not in ok:
                    raise BridgeError(f"Bridge returned HTTP {response.status}", response.status)
                if response.content_type != "application/json":
                    return response.status, None
                try:
                    return response.status, await response.json()
                except (ValueError, ClientError) as exc:
                    raise BridgeError("Bridge returned invalid JSON") from exc
    except (ClientError, TimeoutError) as exc:
        raise BridgeError("Cannot reach the Netvue bridge") from exc


def _camera_metadata(data) -> CameraMetadata | None:
    """Ignore unknown/invalid optional fields without rejecting an older bridge."""
    if not isinstance(data, dict):
        return None
    serial = data.get("serial_number")
    firmware = data.get("firmware_version")
    ssid = data.get("wifi_ssid")
    capabilities = data.get("capabilities")
    return CameraMetadata(
        serial_number=serial if isinstance(serial, str) and serial else None,
        firmware_version=firmware if isinstance(firmware, str) and firmware else None,
        capabilities={
            key: capabilities[key] for key in ("audio", "flip", "light", "sd_card")
            if isinstance(capabilities, dict) and type(capabilities.get(key)) is bool
        },
        wifi_ssid=ssid if isinstance(ssid, str) else None,
    )


def _camera_health(health) -> CameraHealth | None:
    if health is None:
        return None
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
    return CameraHealth(
        health["state"], health.get("last_frame_at"), health["reconnection_count"],
        health["downtime_seconds"], health.get("last_error"), float(frame_rate),
        None if bitrate is None else float(bitrate), width, height,
    )


def parse_camera(data, host: str, stream_name: str) -> SessionStatus:
    """Session of one bridge camera, checked against the stream HA expects."""
    if (not isinstance(data, dict) or data.get("host") != host
            or data.get("stream_name") != stream_name
            or data.get("rtsp_url") != stream_url_from_name(stream_name)
            or data.get("state") not in ("supervising", "stopping", "stopped", "failed")
            or ("error" in data and not isinstance(data["error"], str))):
        raise BridgeError("Bridge returned inconsistent camera settings")
    port = data.get("connection_port")
    return SessionStatus(
        data["state"], data.get("error"), _camera_metadata(data.get("metadata")),
        port if type(port) is int and 1 <= port <= 65535 else None,
        _camera_health(data.get("health")),
        _sub_stream_state(data.get("sub_stream")),
        QUALITY_SD if data.get("quality") == QUALITY_SD else QUALITY_HD,
    )


def _sub_stream_state(data) -> str | None:
    state = data.get("state") if isinstance(data, dict) else None
    return state if state in ("connecting", "connected", "unavailable") else None


class BridgeStatus(NamedTuple):
    cameras: dict[str, dict]  # by host, raw (parsed by parse_camera)
    version: str | None
    # None from a bridge older than the field.
    revision: int | None


async def async_get_status(hass: HomeAssistant) -> BridgeStatus:
    _, data = await async_request(hass, "GET", "status")
    cameras = data.get("cameras") if isinstance(data, dict) else None
    if not isinstance(cameras, list) or not all(
            isinstance(camera, dict) and isinstance(camera.get("host"), str)
            for camera in cameras):
        raise BridgeError("Bridge returned an invalid status")
    version, revision = data.get("version"), data.get("revision")
    return BridgeStatus(
        {camera["host"]: camera for camera in cameras},
        version if isinstance(version, str) else None,
        revision if type(revision) is int else None,
    )


async def async_add_camera(
    hass: HomeAssistant, host: str, stream_name: str, quality: str
) -> SessionStatus:
    """Start the camera's session; an existing session is returned unchanged."""
    camera = {"host": host, "stream_name": stream_name}
    if quality != QUALITY_HD:
        # Only then: a bridge older than the setting refuses the field.
        camera["quality"] = quality
    _, data = await async_request(hass, "POST", "cameras", ok=(200, 202), json=camera)
    return parse_camera(data, host, stream_name)


async def async_stop_camera(hass: HomeAssistant, host: str) -> None:
    """Stop a session, which the bridge then leaves stopped."""
    await async_request(hass, "POST", f"cameras/{quote(host, safe='.')}/stop")


async def async_start_camera(hass: HomeAssistant, host: str, stream_name: str) -> SessionStatus:
    """Restart a stopped or failed session."""
    _, data = await async_request(
        hass, "POST", f"cameras/{quote(host, safe='.')}/start", ok=(200, 202))
    return parse_camera(data, host, stream_name)


async def async_delete_camera(hass: HomeAssistant, host: str) -> None:
    """Stop and forget the camera's session; an absent camera is not an error."""
    await async_request(hass, "DELETE", f"cameras/{quote(host, safe='.')}", ok=(200, 404))


async def async_set_turn(hass: HomeAssistant, key_id: str, api_token: str) -> None:
    """Send the TURN settings, which the bridge keeps in memory only."""
    await async_request(hass, "PUT", "webrtc/config", json={
        "enabled": bool(key_id and api_token), "key_id": key_id, "api_token": api_token,
    })


async def async_discover_cameras(hass: HomeAssistant) -> dict[str, str | None]:
    """Serial number (None if not given) of each camera found by a LAN discovery scan
    of the bridge, by address; no session is started."""
    _, data = await async_request(hass, "POST", "discovery", timeout=DISCOVERY_TIMEOUT)
    if not isinstance(data, dict) or not isinstance(data.get("cameras"), list):
        raise BridgeError("Bridge returned invalid discovery results")
    found: dict[str, str | None] = {}
    for camera in data["cameras"]:
        if not isinstance(camera, dict) or not isinstance(camera.get("host"), str):
            raise BridgeError("Bridge returned invalid discovery results")
        try:
            host = validate_host(camera["host"])
        except ValueError as exc:
            raise BridgeError("Bridge returned invalid discovery results") from exc
        metadata = _camera_metadata(camera.get("metadata"))
        found.setdefault(host, metadata.serial_number if metadata else None)
    return found
