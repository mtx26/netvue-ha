"""Isolated Home Assistant harness: real core, real flows/registries, fake local bridge.

The Home Assistant version is pinned in requirements-homeassistant.txt.
pytest-homeassistant-custom-component is deliberately not used: its latest
release pins homeassistant==2026.2.3 and does not import with 2026.11.x.
Every test gets a fresh HA instance in a temporary config directory, a
loopback fake bridge manager and a patched RTSP probe; no real camera, network
or production Home Assistant is involved.
"""

import asyncio
import re
import socket
import tempfile
import unittest
from typing import NamedTuple
from unittest.mock import AsyncMock, patch

from aiohttp import web
from aiohttp.resolver import ThreadedResolver
from homeassistant import bootstrap, config_entries, core, loader
from homeassistant.auth import auth_manager_from_config
from homeassistant.helpers import entity_registry as er

from custom_components.netvue_local import bridge_api
from custom_components.netvue_local.const import DOMAIN, SUBENTRY_CAMERA

HOST = "192.168.10.2"
STREAM_NAME = "netvue_192_168_10_2"


class Camera(NamedTuple):
    """A camera: the bridge config entry and the camera's subentry id."""

    entry: config_entries.ConfigEntry
    id: str


class _Resolver(ThreadedResolver):
    async def real_close(self) -> None:  # HA closes its resolver through this hook
        await self.close()


class FakeBridge:
    """Minimal Netvue Bridge session manager (same contract as the Go API)."""

    def __init__(self) -> None:
        self.cameras: dict[str, dict] = {}
        # What the camera at an address advertises, read again by a new session.
        self._advertised: dict[str, dict] = {}
        self.added: list[dict] = []  # bodies of the camera additions
        self.discovered: list[str | dict] = []
        self.requests: list[tuple[str, str]] = []
        self.status_override: int | None = None
        self.turn_response: dict | None = None
        self.turn_refused = False  # TURN settings answered HTTP 400
        self.turn_errors = 0  # next TURN settings answered HTTP 503
        # Fields of GET /status naming the bridge; {} for a bridge older than them.
        self.version = {"version": "dev", "revision": bridge_api.BRIDGE_REVISION}
        self.restart()
        self.port = _free_port()
        self._runner: web.AppRunner | None = None

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/api/v1"

    async def start(self) -> None:
        app = web.Application()
        base = "/api/v1/cameras"
        app.router.add_get("/api/v1/status", self._status)
        app.router.add_post("/api/v1/discovery", self._discovery)
        app.router.add_get("/api/v1/webrtc/ice", self._ice)
        app.router.add_route("*", "/api/v1/webrtc/config", self._webrtc_config)
        app.router.add_post(base, self._create)
        app.router.add_get(base + "/{host}", self._get)
        app.router.add_post(base + "/{host}/start", self._start)
        app.router.add_post(base + "/{host}/stop", self._stop)
        app.router.add_delete(base + "/{host}", self._delete)
        self._runner = web.AppRunner(app)
        await self._runner.setup()
        await web.TCPSite(self._runner, "127.0.0.1", self.port).start()

    def restart(self) -> None:
        """Simulate a bridge restart: it starts the cameras of its cameras file again
        (address, stream name, quality), but loses TURN, kept in memory only."""
        self.cameras = {
            host: {key: camera[key] for key in ("host", "stream_name", "quality", "rtsp_url")}
            | {"state": "supervising"}
            for host, camera in self.cameras.items()}
        self.webrtc_config = {"enabled": False, "key_id": "", "token_configured": False}

    async def stop(self) -> None:
        """Make the manager unreachable (connection refused)."""
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None

    def _forced(self, request):
        self.requests.append((request.method, request.path))
        if self.status_override is not None:
            return web.Response(status=self.status_override)
        return None

    async def _status(self, request):
        return self._forced(request) or web.json_response(
            {"cameras": [self.cameras[host] for host in sorted(self.cameras)], **self.version})

    async def _discovery(self, request):
        return self._forced(request) or web.json_response(
            {"cameras": [{"host": host} if isinstance(host, str) else host
                         for host in self.discovered]})

    async def _ice(self, request):
        if not self.webrtc_config["enabled"]:
            return web.Response(status=204)
        if self.turn_response is None:  # Cloudflare gave no credentials
            return web.json_response({"error": "unavailable"}, status=503)
        return web.json_response(self.turn_response)

    async def _webrtc_config(self, request):
        if request.method == "GET":
            return web.json_response({
                key: value for key, value in self.webrtc_config.items()
                if key != "api_token"
            })
        if (forced := self._forced(request)) is not None:
            return forced
        if self.turn_errors:
            self.turn_errors -= 1
            return web.Response(status=503)
        if self.turn_refused:
            return web.json_response({"error": "invalid TURN settings"}, status=400)
        config = {**self.webrtc_config, **await request.json()}
        if "api_token" in config:
            config["token_configured"] = bool(config["api_token"])
        # Like the Go manager (validTURNSettings).
        if ((config["key_id"] and not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", config["key_id"]))
                or re.search(r"\s", config.get("api_token", ""))
                or (config["enabled"] and not (config["key_id"] and config["token_configured"]))):
            return web.json_response({"error": "invalid TURN settings"}, status=400)
        self.webrtc_config = config
        return web.json_response({
            key: value for key, value in self.webrtc_config.items()
            if key != "api_token"
        })

    async def _create(self, request):
        if (forced := self._forced(request)) is not None:
            return forced
        data = await request.json()
        self.added.append(dict(data))
        # Like Manager.AddCamera: idempotent, 409 on another stream name or quality,
        # or on a stream name another address uses.
        data.setdefault("quality", "hd")
        if (existing := self.cameras.get(data["host"])) is not None:
            if (existing["stream_name"], existing["quality"]) != (data["stream_name"], data["quality"]):
                return web.json_response({"error": "conflict"}, status=409)
            return web.json_response(existing)
        if any(camera["stream_name"] == data["stream_name"] for camera in self.cameras.values()):
            return web.json_response({"error": "conflict"}, status=409)
        camera = {**data, "rtsp_url": f"rtsp://127.0.0.1:8554/{data['stream_name']}",
                  "state": "supervising", **self._advertised.pop(data["host"], {})}
        self.cameras[data["host"]] = camera
        return web.json_response(camera, status=202)

    async def _get(self, request):
        if (forced := self._forced(request)) is not None:
            return forced
        camera = self.cameras.get(request.match_info["host"])
        return web.json_response(camera) if camera else web.Response(status=404)

    async def _start(self, request):
        if (forced := self._forced(request)) is not None:
            return forced
        camera = self.cameras.get(request.match_info["host"])
        if camera is None:
            return web.Response(status=404)
        camera.update(state="supervising")
        camera.pop("error", None)
        return web.json_response(camera, status=202)

    async def _stop(self, request):
        if (forced := self._forced(request)) is not None:
            return forced
        camera = self.cameras.get(request.match_info["host"])
        if camera is None:
            return web.Response(status=404)
        camera.update(state="stopped")
        return web.json_response(camera)

    async def _delete(self, request):
        if (forced := self._forced(request)) is not None:
            return forced
        host = request.match_info["host"]
        found = self.cameras.pop(host, None)
        if found:
            self._advertised[host] = {key: found[key] for key in ("metadata", "connection_port")
                                      if key in found}
        return web.Response(status=200 if found else 404)


class FakeFrigate:
    """The Frigate API calls of Netvue Local (Frigate 0.18)."""

    def __init__(self) -> None:
        self.config = {"cameras": {}, "go2rtc": {}}
        self.requests: list[tuple[str, str, dict | None, dict]] = []
        self.cache_bypass: list[str | None] = []  # X-Cache-Bypass of each request
        self.status = 200
        self.failures = 0  # next requests answered HTTP 500, as Frigate starting
        self.refusals = 0  # next changes answered HTTP 400, as a configuration Frigate refuses
        self.hold: asyncio.Event | None = None  # answers wait for it once received
        self.port = _free_port()
        self._runner: web.AppRunner | None = None

    async def start(self) -> None:
        app = web.Application()
        app.router.add_route("*", "/api/{path:.*}", self._handle)
        self._runner = web.AppRunner(app)
        await self._runner.setup()
        await web.TCPSite(self._runner, "127.0.0.1", self.port).start()

    async def stop(self) -> None:
        """Make Frigate unreachable (connection refused)."""
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None

    async def _handle(self, request):
        body = await request.json() if request.can_read_body else None
        self.requests.append((request.method, request.match_info["path"], body,
                              dict(request.query)))
        self.cache_bypass.append(request.headers.get("X-Cache-Bypass"))
        if self.hold is not None:
            await self.hold.wait()
        if self.failures:
            self.failures -= 1
            return web.Response(status=500)
        if self.status != 200:
            return web.Response(status=self.status)
        if self.refusals and request.method != "GET":
            self.refusals -= 1
            return web.Response(status=400)
        if request.method == "GET":
            return web.json_response(self.config)
        return web.json_response({"success": True})


class HassTestCase(unittest.IsolatedAsyncioTestCase):
    """Fresh real HomeAssistant per test; assert on states, registries and the bridge."""

    async def asyncSetUp(self) -> None:
        self.bridge = FakeBridge()
        await self.bridge.start()
        self.rtsp_available = True
        self._tmp = tempfile.TemporaryDirectory(prefix="netvue-ha-test-")
        patches = [
            patch.object(bridge_api, "API_URL", self.bridge.url),
            patch("custom_components.netvue_local.coordinator.async_probe_stream",
                  side_effect=self._probe),
            # http must never bind port 8123 (it would clash with a real HA on this host).
            patch("homeassistant.components.http.HomeAssistantHTTP.async_bind",
                  new_callable=AsyncMock),
            patch("homeassistant.components.http.HomeAssistantHTTP.start",
                  new_callable=AsyncMock),
            patch("homeassistant.components.http.async_get_source_ip",
                  new=AsyncMock(return_value="127.0.0.1")),
            # HA would otherwise open a real mDNS (zeroconf) socket for its DNS resolver.
            patch("homeassistant.helpers.aiohttp_client._async_make_resolver",
                  side_effect=lambda _hass: _Resolver()),
        ]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)
        hass = self.hass = core.HomeAssistant(self._tmp.name)
        loader.async_setup(hass)
        hass.config.skip_pip = True
        hass.config.components.add("homeassistant")
        hass.config_entries = config_entries.ConfigEntries(hass, {"homeassistant": {}})
        await bootstrap.async_load_base_functionality(hass)
        hass.auth = await auth_manager_from_config(hass, [], [])
        hass.set_state(core.CoreState.running)
        self.addAsyncCleanup(self._cleanup)

    async def _probe(self, _url: str) -> bool:
        return self.rtsp_available

    async def _cleanup(self) -> None:
        await self.hass.async_stop(force=True)
        await self.bridge.stop()
        await asyncio.get_running_loop().shutdown_default_executor()
        self._tmp.cleanup()

    # -- helpers ---------------------------------------------------------
    async def setup_bridge(self, key_id: str = "", api_token: str = ""):
        """Add the bridge entry through the config flow, as a user would."""
        flow = self.hass.config_entries.flow
        result = await flow.async_init(DOMAIN, context={"source": "user"})
        result = await flow.async_configure(
            result["flow_id"], {"turn_key_id": key_id, "turn_api_token": api_token})
        assert result["type"] == "create_entry", result
        await self.hass.async_block_till_done()
        return result["result"]

    @property
    def bridge_entry(self):
        entries = self.hass.config_entries.async_entries(DOMAIN)
        return entries[0] if entries else None

    async def camera_flow(self, user_input: dict | None = None):
        """Open the "Add camera" flow of the bridge entry (and submit it if asked)."""
        manager = self.hass.config_entries.subentries
        result = await manager.async_init(
            (self.bridge_entry.entry_id, SUBENTRY_CAMERA), context={"source": "user"})
        if user_input is not None:
            result = await manager.async_configure(result["flow_id"], user_input)
        return result

    async def create_entry(self, host: str = HOST, name: str = "Test") -> Camera:
        """Add a camera (and the bridge entry first if needed), as a user would."""
        if self.bridge_entry is None:
            await self.setup_bridge()
        result = await self.camera_flow({"name": name, "host": host})
        assert result["type"] == "create_entry", result
        await self.hass.async_block_till_done()
        entry = self.bridge_entry
        subentry_id = next(subentry_id for subentry_id, subentry in entry.subentries.items()
                           if subentry.data["host"] == host)
        return Camera(entry, subentry_id)

    def add_v1_entry(self, data: dict, title: str = "Old", options: dict | None = None,
                     disabled_by=None):
        """Store a per-camera entry of a version before 0.6, without setting it up."""
        entry = config_entries.ConfigEntry(
            data=data, domain=DOMAIN, title=title, version=1, minor_version=1,
            source="user", options=options or {}, unique_id=None, discovery_keys={},
            subentries_data=(), disabled_by=disabled_by,
        )
        # As Home Assistant's own MockConfigEntry.add_to_hass does.
        self.hass.config_entries._entries[entry.entry_id] = entry
        return entry

    def entity_id(self, camera: Camera, domain: str, suffix: str | None = None) -> str:
        """Resolve an entity by unique id (entity names are translated)."""
        unique_id = camera.id if suffix is None else f"{camera.id}_{suffix}"
        found = er.async_get(self.hass).async_get_entity_id(domain, DOMAIN, unique_id)
        assert found is not None, f"no {domain} entity {unique_id}"
        return found

    async def start_frigate(self) -> None:
        """A fake Frigate API in `self.frigate`, stopped after the test."""
        self.frigate = FakeFrigate()
        await self.frigate.start()
        self.addAsyncCleanup(self.frigate.stop)

    async def add_frigate_entry(self):
        """The Frigate integration's entry, at the URL of `self.frigate`."""
        entry = config_entries.ConfigEntry(
            data={"url": f"http://127.0.0.1:{self.frigate.port}/"}, domain="frigate",
            title="Frigate", version=1, minor_version=1, source="user", options={},
            unique_id=None, discovery_keys={}, subentries_data=(),
        )
        # The Frigate integration is not installed here: its setup fails, its entry stays.
        await self.hass.config_entries.async_add(entry)
        await self.hass.async_block_till_done()
        return entry

    def state(self, camera: Camera, domain: str, suffix: str | None = None):
        return self.hass.states.get(self.entity_id(camera, domain, suffix))

    async def refresh(self, _camera: Camera | None = None) -> None:
        await self.bridge_entry.runtime_data.async_refresh()
        await self.hass.async_block_till_done()


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]
