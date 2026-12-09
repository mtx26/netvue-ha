"""Offer each Netvue camera to Frigate once, after Frigate's "Add Camera" wizard.

Frigate is reached at the URL of its Home Assistant integration. A camera whose
bridge stream Frigate already reads, under any name, is left alone, and a camera
is offered only once: one removed from Frigate later does not come back. Nothing
is ever changed or removed in Frigate.
"""

import asyncio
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
# Camera subentry flag: the camera was added to Frigate or found there.
CONF_FRIGATE_OFFERED = "frigate_offered"


class FrigateError(Exception):
    """Frigate refused or answered unexpectedly."""


def frigate_name(camera: ConfigSubentry) -> str:
    """Name a camera gets when offered to Frigate: `Entrée` → `entree`."""
    return slugify(camera.title) or stream_name_for_host(camera.data[CONF_HOST])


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


def _uses_stream(config: dict, stream_name: str) -> bool:
    paths = {f"/{stream_name}", f"/{stream_name}_sd"}
    sources = [
        item.get("path") for camera in (config.get("cameras") or {}).values()
        for item in camera.get("ffmpeg", {}).get("inputs", [])
    ]
    for stream in ((config.get("go2rtc") or {}).get("streams") or {}).values():
        sources.extend(stream if isinstance(stream, list) else [stream])
    return any(_bridge_path(source) in paths for source in sources)


async def async_add_to_frigate(
    hass: HomeAssistant, entry: ConfigEntry, camera: ConfigSubentry
) -> None:
    """Add the camera to Frigate if Frigate is installed and does not read its stream yet."""
    if camera.data.get(CONF_FRIGATE_OFFERED):
        return
    # shortcut: with several Frigate servers, only the first one gets the cameras.
    frigate = next(iter(hass.config_entries.async_entries(
        FRIGATE_DOMAIN, include_ignore=False, include_disabled=False)), None)
    url = frigate and str(frigate.data.get("url") or "").rstrip("/")
    if not url:
        return
    stream_name = stream_name_for_host(camera.data[CONF_HOST])
    stream_url = stream_url_from_name(stream_name)
    name = frigate_name(camera)
    session = async_get_clientsession(hass)
    created = False

    async def request(method: str, path: str, **kwargs) -> dict:
        async with session.request(method, f"{url}/api/{path}", **kwargs) as response:
            if response.status != 200:
                raise FrigateError(f"{method} /api/{path}: HTTP {response.status}")
            data = await response.json(content_type=None)
            if not isinstance(data, dict):
                raise FrigateError(f"{method} /api/{path}: invalid response")
            return data

    def offered() -> None:
        # The camera may have been removed or changed during the requests.
        current = entry.subentries.get(camera.subentry_id)
        if current is not None and current.data[CONF_HOST] == camera.data[CONF_HOST]:
            hass.config_entries.async_update_subentry(
                entry, current, data={**current.data, CONF_FRIGATE_OFFERED: True})

    try:
        async with asyncio.timeout(REQUEST_TIMEOUT):
            config = await request("GET", "config")
            if _uses_stream(config, stream_name):
                offered()
                return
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
            return
    else:
        _LOGGER.info("Camera %s added to Frigate as %s", camera.title, name)
    offered()
    # The Frigate integration creates the entities of the new camera on reload.
    hass.config_entries.async_schedule_reload(frigate.entry_id)
