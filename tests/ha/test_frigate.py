"""Adding Netvue cameras to Frigate, against a fake Frigate API."""

from unittest.mock import patch

from aiohttp import web
from homeassistant import config_entries

from harness import STREAM_NAME, HassTestCase, _free_port

STREAM_URL = f"rtsp://127.0.0.1:8554/{STREAM_NAME}"


class FakeFrigate:
    """The Frigate API calls of the camera wizard (Frigate 0.18)."""

    def __init__(self) -> None:
        self.config = {"cameras": {}, "go2rtc": {}}
        self.requests: list[tuple[str, str, dict | None, dict]] = []
        self.status = 200
        self.port = _free_port()

    async def start(self) -> None:
        app = web.Application()
        app.router.add_route("*", "/api/{path:.*}", self._handle)
        self._runner = web.AppRunner(app)
        await self._runner.setup()
        await web.TCPSite(self._runner, "127.0.0.1", self.port).start()

    async def _handle(self, request):
        body = await request.json() if request.can_read_body else None
        self.requests.append((request.method, request.match_info["path"], body,
                              dict(request.query)))
        if self.status != 200:
            return web.Response(status=self.status)
        if request.method == "GET":
            return web.json_response(self.config)
        return web.json_response({"success": True})


class FrigateTests(HassTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.frigate = FakeFrigate()
        await self.frigate.start()
        self.addAsyncCleanup(self.frigate._runner.cleanup)
        self.reloads = []
        reload = patch.object(config_entries.ConfigEntries, "async_schedule_reload",
                              lambda _self, entry_id: self.reloads.append(entry_id))
        reload.start()
        self.addCleanup(reload.stop)

    async def add_frigate_entry(self):
        entry = config_entries.ConfigEntry(
            data={"url": f"http://127.0.0.1:{self.frigate.port}/"}, domain="frigate",
            title="Frigate", version=1, minor_version=1, source="user", options={},
            unique_id=None, discovery_keys={}, subentries_data=(),
        )
        # The Frigate integration is not installed here: its setup fails, its entry stays.
        await self.hass.config_entries.async_add(entry)
        await self.hass.async_block_till_done()
        return entry

    def changes(self):
        return [item for item in self.frigate.requests if item[0] != "GET"]

    async def test_new_camera_is_added_like_the_frigate_wizard(self):
        frigate = await self.add_frigate_entry()
        await self.create_entry(name="Entrée")
        sources = [f"{STREAM_URL}#backchannel=0", STREAM_URL, "ffmpeg:entree#audio=opus"]
        self.assertEqual(self.changes(), [
            ("PUT", "config/set", {
                "requires_restart": 1,
                "update_topic": "config/cameras/entree/add",
                "config_data": {"cameras": {"entree": {
                    "enabled": True,
                    "ffmpeg": {
                        "inputs": [
                            {"path": f"{STREAM_URL}_sd", "roles": ["detect"]},
                            {"path": STREAM_URL, "roles": ["record"]},
                        ],
                        "output_args": {"record": "preset-record-generic-audio-copy"},
                    },
                    "detect": {"width": 640, "height": 360, "fps": 5},
                    "friendly_name": "Entrée",
                }}},
            }, {}),
            ("PUT", "config/set", {
                "requires_restart": 0,
                "config_data": {"go2rtc": {"streams": {"entree": sources}}},
            }, {}),
            ("PUT", "go2rtc/streams/entree", None, {"src": sources[0]}),
        ])
        self.assertEqual(self.reloads, [frigate.entry_id])

        # Offered once: a camera removed from Frigate afterwards does not come back.
        self.frigate.requests.clear()
        entry = self.hass.config_entries.async_entries("netvue_local")[0]
        await self.hass.config_entries.async_reload(entry.entry_id)
        await self.hass.async_block_till_done()
        self.assertEqual(self.frigate.requests, [])

    async def test_camera_whose_stream_frigate_reads_is_left_alone(self):
        await self.add_frigate_entry()
        for source in (
            f"rtsp://localhost:8554/{STREAM_NAME}_sd",
            f"ffmpeg:rtsp://192.168.1.4:8554/{STREAM_NAME}#video=copy",
        ):
            with self.subTest(source=source):
                self.frigate.requests.clear()
                # Under another name, through a go2rtc restream.
                self.frigate.config["go2rtc"]["streams"] = {"porch": [source]}
                entry = await self.create_entry(name="Garage")
                self.assertEqual(self.changes(), [])
                self.assertEqual(self.reloads, [])
                self.assertTrue(entry.data["frigate_offered"])
                await self.hass.config_entries.async_remove(entry.entry_id)

    async def test_name_taken_in_frigate_is_not_overwritten(self):
        await self.add_frigate_entry()
        other = {"ffmpeg": {"inputs": [{"path": "rtsp://192.168.1.5/live", "roles": ["detect"]}]}}
        for config in ({"cameras": {"garage": other}, "go2rtc": {}},
                       {"cameras": {}, "go2rtc": {"streams": {"garage": ["rtsp://192.168.1.9/x"]}}}):
            with self.subTest(config=config):
                self.frigate.config = config
                with self.assertLogs("custom_components.netvue_local", "WARNING") as logs:
                    entry = await self.create_entry(name="Garage")
                self.assertIn("already named garage", logs.output[0])
                self.assertEqual(self.changes(), [])
                self.assertIs(entry.state, config_entries.ConfigEntryState.LOADED)
                # Not offered: retried at the next load.
                self.assertNotIn("frigate_offered", entry.data)
                await self.hass.config_entries.async_remove(entry.entry_id)

    async def test_refusing_frigate_does_not_block_the_camera(self):
        await self.add_frigate_entry()
        self.frigate.status = 401
        with self.assertLogs("custom_components.netvue_local", "WARNING") as logs:
            entry = await self.create_entry()
        self.assertIn("HTTP 401", logs.output[0])
        self.assertIs(entry.state, config_entries.ConfigEntryState.LOADED)
        self.assertEqual(self.reloads, [])

    async def test_without_enabled_frigate_nothing_is_requested(self):
        frigate = await self.add_frigate_entry()
        await self.hass.config_entries.async_set_disabled_by(
            frigate.entry_id, config_entries.ConfigEntryDisabler.USER)
        entry = await self.create_entry()
        self.assertEqual(self.frigate.requests, [])
        self.assertIs(entry.state, config_entries.ConfigEntryState.LOADED)
