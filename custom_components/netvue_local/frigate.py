"""Offer each Netvue camera to Frigate once, after Frigate's "Add Camera" wizard.

Frigate is reached at the URL of its Home Assistant integration. A camera whose
bridge stream Frigate already reads, under any name, is left alone, and a camera
is offered only once: one removed from Frigate later does not come back. When a
camera's address changes, its Frigate camera and go2rtc stream follow it; nothing
else is ever changed or removed in Frigate. The camera's name in Frigate, given
or found, is kept to match Frigate's alerts, and found again by its bridge stream
each time Frigate starts, in case the camera was renamed there.
"""

import asyncio
from collections.abc import Awaitable, Callable
import logging
from urllib.parse import urlsplit

from aiohttp import ClientError
from homeassistant.config_entries import ConfigEntry, ConfigSubentry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.util import slugify

from .const import CONF_HOST
from .rtsp import stream_name_for_host, stream_url_from_name

_LOGGER = logging.getLogger(__name__)

FRIGATE_DOMAIN = "frigate"
REQUEST_TIMEOUT = 10
# Frigate says it is online before its API answers (HTTP 500 meanwhile).
STARTUP_ATTEMPTS = 6
STARTUP_RETRY_DELAY = 10
# Camera subentry data: the camera was added to Frigate or found there, its
# name in Frigate, and the camera address Frigate reads.
CONF_FRIGATE_OFFERED = "frigate_offered"
CONF_FRIGATE_CAMERA = "frigate_camera"
CONF_FRIGATE_HOST = "frigate_host"


class FrigateError(Exception):
    """Frigate refused or answered unexpectedly."""


def frigate_name(camera: ConfigSubentry) -> str:
    """Name of the camera in Frigate: kept when offered, else `Entrée` → `entree`."""
    return (camera.data.get(CONF_FRIGATE_CAMERA) or slugify(camera.title)
            or stream_name_for_host(camera.data[CONF_HOST]))


# Objects Frigate tracks on the cameras it gets, offered for the phone alerts.
TRACKED_OBJECTS = ["person", "car", "dog", "cat"]
# The camera's clock (top left) and logo (top right) change the image every
# second; without masks, Frigate takes them for motion.
MOTION_MASKS = {
    "timestamp": {"friendly_name": "Timestamp", "coordinates": "0.02,0.02,0.37,0.02,0.37,0.13,0.02,0.13"},
    "logo": {"friendly_name": "Netvue logo", "coordinates": "0.8,0.02,0.98,0.02,0.98,0.13,0.8,0.13"},
}


def frigate_camera(title: str, name: str, stream_url: str) -> dict:
    # Detection on the bridge's SD sub-stream (640×360), recording of the HD stream.
    # shortcut: assumes the sub-stream is on (NETVUE_SUB_STREAM unset), edit the
    # camera in Frigate otherwise.
    camera = {
        "enabled": True,
        "ffmpeg": {
            "inputs": [
                {"path": f"{stream_url}_sd", "roles": ["detect"]},
                {"path": stream_url, "roles": ["record"]},
            ],
            "output_args": {"record": "preset-record-generic-audio-copy"},
        },
        "detect": {"width": 640, "height": 360, "fps": 5},
        "objects": {"track": TRACKED_OBJECTS},
        "motion": {"mask": MOTION_MASKS},
    }
    if title != name:
        camera["friendly_name"] = title
    return camera


def go2rtc_sources(name: str, stream_url: str) -> list[str]:
    # The wizard's recipe for two-way cameras: the microphone opens its own
    # connection (go2rtc 1.9.14 cannot add it to a playing one), and WebRTC
    # needs the camera's AAC as Opus.
    return [f"{stream_url}#backchannel=0", stream_url, f"ffmpeg:{name}#audio=opus"]


def _bridge_path(source) -> str | None:
    """Path of a source on the bridge's RTSP port, whatever host or options it uses."""
    if not isinstance(source, str):
        return None
    try:
        url = urlsplit(source.removeprefix("ffmpeg:").split("#")[0])
        port = url.port
    except ValueError:
        return None
    return url.path if url.scheme == "rtsp" and port == 8554 else None


def _camera_reading(config: dict, stream_name: str) -> str | None:
    """Name of the Frigate camera that reads the bridge stream, None if none does."""
    paths = {f"/{stream_name}", f"/{stream_name}_sd"}
    for name, camera in (config.get("cameras") or {}).items():
        if any(_bridge_path(item.get("path")) in paths
               for item in camera.get("ffmpeg", {}).get("inputs", [])):
            return name
    # shortcut: a go2rtc stream stands for the camera of the same name, as
    # Frigate names a camera's live stream.
    for name, stream in ((config.get("go2rtc") or {}).get("streams") or {}).items():
        if any(_bridge_path(source) in paths
               for source in (stream if isinstance(stream, list) else [stream])):
            return name
    return None


async def async_add_to_frigate(
    hass: HomeAssistant, entry: ConfigEntry, cameras: list[ConfigSubentry]
) -> None:
    """Add to Frigate, if installed, the cameras not offered yet, one at a time,
    and point it at the new address of the cameras that moved."""
    cameras = [camera for camera in cameras
               if camera.data.get(CONF_FRIGATE_HOST) != camera.data[CONF_HOST]]
    frigate = _frigate_entry(hass)
    if not cameras or frigate is None:
        return
    request = _requester(hass, frigate)
    # Each camera starts from Frigate's configuration as the previous one left it.
    added = [await (_async_move_camera if camera.data.get(CONF_FRIGATE_OFFERED)
                    else _async_add_camera)(hass, entry, camera, request)
             for camera in cameras]
    if any(added):
        # The Frigate integration creates the entities of the new cameras on reload.
        hass.config_entries.async_schedule_reload(frigate.entry_id)


async def _async_add_camera(
    hass: HomeAssistant, entry: ConfigEntry, camera: ConfigSubentry,
    request: Callable[..., Awaitable[dict]],
) -> bool:
    """Add the camera unless Frigate reads its stream; True if Frigate got a new camera."""
    stream_name = stream_name_for_host(camera.data[CONF_HOST])
    stream_url = stream_url_from_name(stream_name)
    name = frigate_name(camera)
    created = False

    def offered(in_frigate: str) -> None:
        _remember(hass, entry, camera, {
            CONF_FRIGATE_OFFERED: True, CONF_FRIGATE_CAMERA: in_frigate,
            CONF_FRIGATE_HOST: camera.data[CONF_HOST]})

    try:
        async with asyncio.timeout(REQUEST_TIMEOUT):
            config = await request("GET", "config")
            if (reading := _camera_reading(config, stream_name)) is not None:
                offered(reading)
                return False
            streams = (config.get("go2rtc") or {}).get("streams") or {}
            if name in (config.get("cameras") or {}) or name in streams:
                raise FrigateError(f"a Frigate camera or go2rtc stream is already named {name}")
            # The wizard's calls: the camera starts at once; go2rtc gets its first
            # source now and all of them at Frigate's next restart.
            await request("PUT", "config/set", json={
                "requires_restart": 1,
                "update_topic": f"config/cameras/{name}/add",
                "config_data": {"cameras": {name: frigate_camera(camera.title, name, stream_url)}},
            })
            created = True
            sources = go2rtc_sources(name, stream_url)
            await request("PUT", "config/set", json={
                "requires_restart": 0,
                "config_data": {"go2rtc": {"streams": {name: sources}}},
            })
            await request("PUT", f"go2rtc/streams/{name}", params={"src": sources[0]})
    except (ClientError, TimeoutError, ValueError, FrigateError) as exc:
        if created:
            _LOGGER.warning(
                "Camera %s was added to Frigate as %s, but not its go2rtc stream (%s); "
                "add the stream in Frigate's configuration", camera.title, name, exc,
            )
        else:
            # Frigate's internal port needs no login; its authenticated port is refused.
            _LOGGER.warning(
                "Camera %s was not added to Frigate (%s); add it with Frigate's camera wizard",
                camera.title, exc,
            )
            return False
    else:
        _LOGGER.info("Camera %s added to Frigate as %s", camera.title, name)
    offered(name)
    return True


async def _async_move_camera(
    hass: HomeAssistant, entry: ConfigEntry, camera: ConfigSubentry,
    request: Callable[..., Awaitable[dict]],
) -> bool:
    """Point the camera's Frigate camera and go2rtc stream at its current address.

    Only bridge streams of no other camera of the entry are moved, live (Frigate
    restarts the camera's FFmpeg); a camera Frigate does not show is left out,
    and looked for again at the next load.
    """
    name = frigate_name(camera)
    stream_name = stream_name_for_host(camera.data[CONF_HOST])
    others = {stream_name_for_host(other.data[CONF_HOST]) for other in entry.subentries.values()
              if other.subentry_id != camera.subentry_id and CONF_HOST in other.data}

    def moved(source):
        path = _bridge_path(source)
        old = path[1:].removesuffix("_sd") if path else ""
        if not old.startswith("netvue_") or old == stream_name or old in others:
            return source
        return source.replace(path, f"/{stream_name}{path[1 + len(old):]}", 1)

    try:
        async with asyncio.timeout(REQUEST_TIMEOUT):
            config = await request("GET", "config")
            inputs = ((config.get("cameras") or {}).get(name) or {}).get(
                "ffmpeg", {}).get("inputs", [])
            new_inputs = [{**item, "path": moved(item["path"])} if "path" in item else item
                          for item in inputs]
            if new_inputs != inputs:
                await request("PUT", "config/set", json={
                    "requires_restart": 0,
                    "update_topic": f"config/cameras/{name}/ffmpeg",
                    "config_data": {"cameras": {name: {"ffmpeg": {"inputs": new_inputs}}}},
                })
            sources = ((config.get("go2rtc") or {}).get("streams") or {}).get(name) or []
            sources = sources if isinstance(sources, list) else [sources]
            new_sources = [moved(source) for source in sources]
            if new_sources != sources:
                # As when adding: go2rtc gets the first source now, all of them
                # at Frigate's next restart.
                await request("PUT", "config/set", json={
                    "requires_restart": 0,
                    "config_data": {"go2rtc": {"streams": {name: new_sources}}},
                })
                await request("PUT", f"go2rtc/streams/{name}", params={"src": new_sources[0]})
    except (ClientError, TimeoutError, ValueError, FrigateError) as exc:
        # Retried at the next load.
        _LOGGER.warning("Frigate camera %s was not moved to the new address of %s (%s)",
                        name, camera.title, exc)
        return False
    if not inputs and not sources:
        # Frigate's API can still show its configuration without a camera just
        # added: the move is not marked done, or it would never be made.
        return False
    if new_inputs != inputs or new_sources != sources:
        _LOGGER.info("Frigate camera %s now reads %s", name, camera.data[CONF_HOST])
    # The name is kept too, for a camera offered before names were stored.
    _remember(hass, entry, camera, {
        CONF_FRIGATE_CAMERA: name, CONF_FRIGATE_HOST: camera.data[CONF_HOST]})
    return False


async def async_follow_renames(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Find each camera offered to Frigate again by its bridge stream, under a new name."""
    if (frigate := _frigate_entry(hass)) is None:
        return
    request = _requester(hass, frigate)
    for attempt in range(1, STARTUP_ATTEMPTS + 1):
        try:
            async with asyncio.timeout(REQUEST_TIMEOUT):
                config = await request("GET", "config")
            break
        except (ClientError, TimeoutError, ValueError, FrigateError) as exc:
            if attempt == STARTUP_ATTEMPTS:
                _LOGGER.warning("Frigate's camera names were not checked (%s)", exc)
                return
            await asyncio.sleep(STARTUP_RETRY_DELAY)
    for camera in list(entry.subentries.values()):
        if not camera.data.get(CONF_FRIGATE_OFFERED) or CONF_HOST not in camera.data:
            continue
        reading = _camera_reading(config, stream_name_for_host(camera.data[CONF_HOST]))
        if reading not in (None, frigate_name(camera)):
            _LOGGER.info("Camera %s is now %s in Frigate", camera.title, reading)
            _remember(hass, entry, camera, {CONF_FRIGATE_CAMERA: reading})


def _frigate_entry(hass: HomeAssistant) -> ConfigEntry | None:
    # shortcut: with several Frigate servers, only the first one gets the cameras.
    frigate = next(iter(hass.config_entries.async_entries(
        FRIGATE_DOMAIN, include_ignore=False, include_disabled=False)), None)
    return frigate if frigate and frigate.data.get("url") else None


def _requester(hass: HomeAssistant, frigate: ConfigEntry) -> Callable[..., Awaitable[dict]]:
    """Frigate API calls at the URL of its integration, returning the JSON object."""
    url = str(frigate.data["url"]).rstrip("/")
    session = async_get_clientsession(hass)

    async def request(method: str, path: str, **kwargs) -> dict:
        async with session.request(method, f"{url}/api/{path}", **kwargs) as response:
            if response.status != 200:
                raise FrigateError(f"{method} /api/{path}: HTTP {response.status}")
            data = await response.json(content_type=None)
            if not isinstance(data, dict):
                raise FrigateError(f"{method} /api/{path}: invalid response")
            return data

    return request


def _remember(hass: HomeAssistant, entry: ConfigEntry, camera: ConfigSubentry,
              data: dict) -> None:
    """Store Frigate data on the camera, unless it was removed or changed meanwhile."""
    current = entry.subentries.get(camera.subentry_id)
    if current is not None and current.data[CONF_HOST] == camera.data[CONF_HOST]:
        hass.config_entries.async_update_subentry(
            entry, current, data={**current.data, **data})
