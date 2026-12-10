"""Adding Netvue cameras to Frigate, against a fake Frigate API."""

from types import MappingProxyType
from unittest.mock import patch

from aiohttp import web
from homeassistant import config_entries
from homeassistant.config_entries import ConfigSubentry

from custom_components.netvue_local import frigate
from custom_components.netvue_local.alerts import alert_notification
from custom_components.netvue_local.frigate import async_add_to_frigate, async_follow_renames
from harness import STREAM_NAME, HassTestCase, _free_port
from test_alerts import review

STREAM_URL = f"rtsp://127.0.0.1:8554/{STREAM_NAME}"


class FakeFrigate:
    """The Frigate API calls of the camera wizard (Frigate 0.18)."""

    def __init__(self) -> None:
        self.config = {"cameras": {}, "go2rtc": {}}
        self.requests: list[tuple[str, str, dict | None, dict]] = []
        self.status = 200
        self.failures = 0  # next requests answered HTTP 500, as Frigate starting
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
        if self.failures:
            self.failures -= 1
            return web.Response(status=500)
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
        schedule_reload = config_entries.ConfigEntries.async_schedule_reload

        def record_frigate_reload(manager, entry_id):
            # Frigate is not installed here: its reloads are only recorded.
            if manager.async_get_entry(entry_id).domain == "frigate":
                self.reloads.append(entry_id)
            else:
                schedule_reload(manager, entry_id)

        reload = patch.object(config_entries.ConfigEntries, "async_schedule_reload",
                              record_frigate_reload)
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

    async def remove(self, cam):
        self.hass.config_entries.async_remove_subentry(cam.entry, cam.id)
        await self.hass.async_block_till_done()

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
                    "objects": {"track": ["person", "car", "dog", "cat"]},
                    "motion": {"mask": {
                        "timestamp": {"friendly_name": "Timestamp", "coordinates":
                                      "0.02,0.02,0.37,0.02,0.37,0.13,0.02,0.13"},
                        "logo": {"friendly_name": "Netvue logo", "coordinates":
                                 "0.8,0.02,0.98,0.02,0.98,0.13,0.8,0.13"},
                    }},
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

    async def test_alerts_follow_the_frigate_name_after_a_rename_in_home_assistant(self):
        await self.add_frigate_entry()
        cam = await self.create_entry(name="Entrée")
        subentry = cam.entry.subentries[cam.id]
        self.assertEqual(subentry.data["frigate_camera"], "entree")
        self.hass.config_entries.async_update_subentry(cam.entry, subentry, title="Porte")
        await self.hass.async_block_till_done()
        self.assertEqual(alert_notification(cam.entry, review("entree"))["title"], "Porte")
        self.assertIsNone(alert_notification(cam.entry, review("porte")))

    async def test_alerts_follow_a_camera_renamed_in_frigate(self):
        await self.add_frigate_entry()
        cam = await self.create_entry(name="Entrée")
        self.frigate.config = {"cameras": {"porte": {"ffmpeg": {"inputs": [
            {"path": f"{STREAM_URL}_sd", "roles": ["detect"]}]}}}, "go2rtc": {}}
        # Frigate announces itself before its API answers.
        self.frigate.failures = 2
        with patch.object(frigate, "STARTUP_RETRY_DELAY", 0):
            await async_follow_renames(self.hass, cam.entry)
        self.assertEqual(cam.entry.subentries[cam.id].data["frigate_camera"], "porte")
        self.assertEqual(alert_notification(cam.entry, review("porte"))["title"], "Entrée")
        # A camera Frigate no longer reads keeps its name.
        self.frigate.config = {"cameras": {}, "go2rtc": {}}
        await async_follow_renames(self.hass, cam.entry)
        self.assertEqual(cam.entry.subentries[cam.id].data["frigate_camera"], "porte")
        # A Frigate that never answers keeps the names, and says so.
        self.frigate.failures = frigate.STARTUP_ATTEMPTS
        with (patch.object(frigate, "STARTUP_RETRY_DELAY", 0),
              self.assertLogs("custom_components.netvue_local", "WARNING") as logs):
            await async_follow_renames(self.hass, cam.entry)
        self.assertIn("not checked", logs.output[0])
        self.assertEqual(self.frigate.failures, 0)

    async def test_cameras_are_added_one_after_the_other_with_one_frigate_reload(self):
        await self.create_entry(name="Garage")
        await self.create_entry(host="192.168.10.3", name="Jardin")
        frigate = await self.add_frigate_entry()
        await self.hass.config_entries.async_reload(self.bridge_entry.entry_id)
        await self.hass.async_block_till_done()
        self.assertEqual([method for method, *_ in self.frigate.requests],
                         ["GET", "PUT", "PUT", "PUT"] * 2)
        self.assertEqual(self.reloads, [frigate.entry_id])

    async def test_camera_whose_stream_frigate_reads_is_left_alone(self):
        await self.add_frigate_entry()
        reader = {"ffmpeg": {"inputs": [
            {"path": "rtsp://192.168.1.5/live", "roles": ["record"]},
            {"path": f"rtsp://localhost:8554/{STREAM_NAME}_sd", "roles": ["detect"]},
        ]}}
        for config in (
            # Under another name, read directly or through a go2rtc restream.
            {"cameras": {"other": {}, "porch": reader}, "go2rtc": {}},
            {"cameras": {}, "go2rtc": {"streams": {
                "porch": [f"ffmpeg:rtsp://192.168.1.4:8554/{STREAM_NAME}#video=copy"]}}},
        ):
            with self.subTest(config=config):
                self.frigate.requests.clear()
                self.frigate.config = config
                cam = await self.create_entry(name="Garage")
                self.assertEqual(self.changes(), [])
                self.assertEqual(self.reloads, [])
                data = cam.entry.subentries[cam.id].data
                self.assertEqual((data["frigate_offered"], data["frigate_camera"]),
                                 (True, "porch"))
                self.assertEqual(alert_notification(cam.entry, review("porch"))["title"],
                                 "Garage")
                self.assertIsNone(alert_notification(cam.entry, review("garage")))
                await self.remove(cam)

    async def test_name_taken_in_frigate_is_not_overwritten(self):
        await self.add_frigate_entry()
        other = {"ffmpeg": {"inputs": [{"path": "rtsp://192.168.1.5/live", "roles": ["detect"]}]}}
        for config in ({"cameras": {"garage": other}, "go2rtc": {}},
                       {"cameras": {}, "go2rtc": {"streams": {"garage": ["rtsp://192.168.1.9/x"]}}}):
            with self.subTest(config=config):
                self.frigate.config = config
                with self.assertLogs("custom_components.netvue_local", "WARNING") as logs:
                    cam = await self.create_entry(name="Garage")
                self.assertIn("already named garage", logs.output[0])
                self.assertEqual(self.changes(), [])
                self.assertIs(cam.entry.state, config_entries.ConfigEntryState.LOADED)
                # Not offered: retried at the next load.
                self.assertNotIn("frigate_offered", cam.entry.subentries[cam.id].data)
                await self.remove(cam)

    async def test_camera_removed_while_frigate_answers_is_left_removed(self):
        await self.add_frigate_entry()
        self.frigate.config["go2rtc"]["streams"] = {"porch": [STREAM_URL]}
        cam = await self.create_entry()
        camera = cam.entry.subentries[cam.id]
        await self.remove(cam)
        await async_add_to_frigate(self.hass, cam.entry, [ConfigSubentry(
            data=MappingProxyType({"host": camera.data["host"]}), subentry_type="camera",
            title=camera.title, unique_id=camera.unique_id, subentry_id=cam.id)])
        self.assertEqual(cam.entry.subentries, {})

    async def test_refusing_frigate_does_not_block_the_camera(self):
        await self.add_frigate_entry()
        self.frigate.status = 401
        with self.assertLogs("custom_components.netvue_local", "WARNING") as logs:
            cam = await self.create_entry()
        self.assertIn("HTTP 401", logs.output[0])
        self.assertIs(cam.entry.state, config_entries.ConfigEntryState.LOADED)
        self.assertEqual(self.reloads, [])

    async def test_without_enabled_frigate_nothing_is_requested(self):
        frigate = await self.add_frigate_entry()
        await self.hass.config_entries.async_set_disabled_by(
            frigate.entry_id, config_entries.ConfigEntryDisabler.USER)
        cam = await self.create_entry()
        self.assertEqual(self.frigate.requests, [])
        self.assertIs(cam.entry.state, config_entries.ConfigEntryState.LOADED)

    async def move(self, cam, host):
        """Change the camera's address, as its reconfigure step does."""
        subentry = cam.entry.subentries[cam.id]
        self.hass.config_entries.async_update_subentry(
            cam.entry, subentry, unique_id=host, data={**subentry.data, "host": host})
        await self.hass.async_block_till_done()

    async def test_frigate_follows_a_new_camera_address(self):
        await self.add_frigate_entry()
        await self.create_entry(host="192.168.10.20", name="Garage")
        cam = await self.create_entry(name="Entrée")
        old, new = STREAM_URL, "rtsp://127.0.0.1:8554/netvue_192_168_10_9"
        garage_url = "rtsp://127.0.0.1:8554/netvue_192_168_10_20"
        self.frigate.config = {
            "cameras": {"entree": {"ffmpeg": {"inputs": [
                {"path": f"{old}_sd", "roles": ["detect"], "input_args": []},
                {"path": old, "roles": ["record"], "input_args": []},
                # Another camera's stream and a stream off the bridge stay.
                {"path": garage_url, "roles": ["audio"], "input_args": []},
                {"path": "rtsp://192.168.1.5/live", "roles": [], "input_args": []},
            ]}}},
            "go2rtc": {"streams": {"entree": [f"{old}#backchannel=0", old,
                                              "ffmpeg:entree#audio=opus"]}},
        }
        self.frigate.requests.clear()
        self.reloads.clear()
        await self.move(cam, "192.168.10.9")
        sources = [f"{new}#backchannel=0", new, "ffmpeg:entree#audio=opus"]
        self.assertEqual(self.changes(), [
            ("PUT", "config/set", {
                "requires_restart": 0,
                "update_topic": "config/cameras/entree/ffmpeg",
                "config_data": {"cameras": {"entree": {"ffmpeg": {"inputs": [
                    {"path": f"{new}_sd", "roles": ["detect"], "input_args": []},
                    {"path": new, "roles": ["record"], "input_args": []},
                    {"path": garage_url, "roles": ["audio"], "input_args": []},
                    {"path": "rtsp://192.168.1.5/live", "roles": [], "input_args": []},
                ]}}}},
            }, {}),
            ("PUT", "config/set", {
                "requires_restart": 0,
                "config_data": {"go2rtc": {"streams": {"entree": sources}}},
            }, {}),
            ("PUT", "go2rtc/streams/entree", None, {"src": sources[0]}),
        ])
        # Same camera name in Frigate: its integration needs no reload.
        self.assertEqual(self.reloads, [])
        data = cam.entry.subentries[cam.id].data
        self.assertEqual((data["frigate_host"], data["frigate_camera"]),
                         ("192.168.10.9", "entree"))
        self.assertEqual(alert_notification(cam.entry, review("entree"))["title"], "Entrée")

        # Followed once: the next loads ask Frigate nothing.
        self.frigate.requests.clear()
        await self.hass.config_entries.async_reload(cam.entry.entry_id)
        await self.hass.async_block_till_done()
        self.assertEqual(self.frigate.requests, [])

    async def test_moved_camera_not_shown_by_frigate_is_moved_once_it_is(self):
        await self.add_frigate_entry()
        cam = await self.create_entry(name="Entrée")
        # Just added, or removed: Frigate's API does not show the camera.
        self.frigate.requests.clear()
        await self.move(cam, "192.168.10.9")
        self.assertEqual([method for method, *_ in self.frigate.requests], ["GET"])
        self.assertNotEqual(cam.entry.subentries[cam.id].data["frigate_host"], "192.168.10.9")
        self.frigate.config = {"cameras": {"entree": {"ffmpeg": {"inputs": [
            {"path": STREAM_URL, "roles": ["detect"]}]}}}, "go2rtc": {}}
        await self.hass.config_entries.async_reload(cam.entry.entry_id)
        await self.hass.async_block_till_done()
        self.assertIn("netvue_192_168_10_9", str(self.changes()))
        self.assertEqual(cam.entry.subentries[cam.id].data["frigate_host"], "192.168.10.9")

    async def test_camera_offered_before_addresses_were_stored_is_checked_once(self):
        await self.add_frigate_entry()
        self.frigate.config = {"cameras": {"entree": {"ffmpeg": {"inputs": [
            {"path": STREAM_URL, "roles": ["detect"]}]}}}, "go2rtc": {}}
        cam = await self.create_entry(name="Entrée")
        subentry = cam.entry.subentries[cam.id]
        self.hass.config_entries.async_update_subentry(cam.entry, subentry, data={
            "host": subentry.data["host"], "frigate_offered": True})
        await self.hass.config_entries.async_reload(cam.entry.entry_id)
        await self.hass.async_block_till_done()
        self.frigate.requests.clear()
        await self.hass.config_entries.async_reload(cam.entry.entry_id)
        await self.hass.async_block_till_done()
        self.assertEqual(self.frigate.requests, [])
        self.assertEqual(cam.entry.subentries[cam.id].data["frigate_camera"], "entree")

    async def test_refused_move_is_retried_at_the_next_load(self):
        await self.add_frigate_entry()
        cam = await self.create_entry(name="Entrée")
        self.frigate.status = 401
        with self.assertLogs("custom_components.netvue_local", "WARNING") as logs:
            await self.move(cam, "192.168.10.9")
        self.assertIn("not moved", logs.output[0])
        self.assertIs(cam.entry.state, config_entries.ConfigEntryState.LOADED)
        self.assertNotEqual(cam.entry.subentries[cam.id].data["frigate_host"], "192.168.10.9")
        self.frigate.status = 200
        self.frigate.config = {"cameras": {"entree": {"ffmpeg": {"inputs": [
            {"path": STREAM_URL, "roles": ["detect"]}]}}}, "go2rtc": {}}
        await self.hass.config_entries.async_reload(cam.entry.entry_id)
        await self.hass.async_block_till_done()
        self.assertEqual(cam.entry.subentries[cam.id].data["frigate_host"], "192.168.10.9")
