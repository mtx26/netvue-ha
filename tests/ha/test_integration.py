"""Real Home Assistant tests: flows, entities, lifecycle, migration, image, WebRTC.

Run from the repository root; see tests/ha/harness.py for the isolation model.
"""

import json
from io import BytesIO
from unittest.mock import AsyncMock, patch

from PIL import Image
import probatio
from homeassistant.components import camera, websocket_api
from homeassistant.components.camera.webrtc import DATA_WEBRTC_PROVIDERS
from homeassistant.config_entries import ConfigEntry, ConfigEntryDisabler, ConfigEntryState
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.storage import Store
from homeassistant.helpers.translation import async_get_translations
from homeassistant.setup import async_setup_component
from webrtc_models import RTCIceServer

from custom_components.netvue_local.bridge_api import BRIDGE_REVISION
from custom_components.netvue_local.const import DOMAIN
from custom_components.netvue_local.diagnostics import async_get_config_entry_diagnostics
from harness import HOST, STREAM_NAME, Camera, HassTestCase

OTHER_HOST = "192.168.10.3"
SERVER = {"urls": ["turns:turn.cloudflare.com:443?transport=tcp"],
          "username": "temporary-user", "credential": "temporary-password"}
TURN = {"enabled": True, "key_id": "synthetic-key", "api_token": "synthetic-secret",
        "token_configured": True}
TURN_OFF = {"enabled": False, "key_id": "", "api_token": "", "token_configured": False}
ENTITY_SUFFIXES = [("binary_sensor", "_detection"), ("binary_sensor", "_unavailable"),
                   ("button", "_restart"), ("camera", ""),
                   ("sensor", "_bitrate"), ("sensor", "_diagnostic"), ("sensor", "_frame_rate"),
                   ("sensor", "_resolution"), ("sensor", "_session")]


def _jpeg(size=(160, 90)) -> bytes:
    out = BytesIO()
    Image.new("RGB", size, "white").save(out, format="JPEG")
    return out.getvalue()


def _fields(result) -> list[dict]:
    fields = probatio.to_field_list(result["data_schema"], custom_serializer=cv.custom_serializer)
    json.dumps(fields)  # the frontend receives them as JSON
    return fields


async def _translated(hass, category: str, key: str) -> dict[str, str]:
    """Text Home Assistant shows for a key of the integration, in each language."""
    return {language: (await async_get_translations(hass, language, category, [DOMAIN]))
            .get(f"component.{DOMAIN}.{category}.{key}") for language in ("en", "fr")}


class BridgeFlowTests(HassTestCase):
    async def test_bridge_entry_without_turn(self):
        flow = self.hass.config_entries.flow
        result = await flow.async_init(DOMAIN, context={"source": "user"})
        self.assertEqual((result["type"], result["step_id"]), ("form", "user"))
        token = next(field for field in _fields(result) if field["name"] == "turn_api_token")
        self.assertEqual(token["selector"]["text"]["type"], "password")
        result = await flow.async_configure(result["flow_id"], {})
        self.assertEqual(result["type"], "create_entry")
        self.assertEqual(result["title"], "Netvue Bridge")
        self.assertEqual(result["data"], {"turn_key_id": "", "turn_api_token": ""})
        await self.hass.async_block_till_done()
        self.assertEqual(result["result"].state, ConfigEntryState.LOADED)
        self.assertEqual(self.bridge.webrtc_config, TURN_OFF)
        # One bridge: a second flow is refused.
        result = await flow.async_init(DOMAIN, context={"source": "user"})
        self.assertEqual((result["type"], result["reason"]), ("abort", "single_instance_allowed"))

    async def test_bridge_entry_with_turn_is_checked_and_keeps_the_token_private(self):
        flow = self.hass.config_entries.flow
        cases = [
            ("unreachable", {"turn_key_id": ""}, "cannot_connect"),
            ("key only", {"turn_key_id": "synthetic-key"}, "turn_incomplete"),
            ("token only", {"turn_api_token": "synthetic-secret"}, "turn_incomplete"),
            ("bad key", {"turn_key_id": "bad key", "turn_api_token": "synthetic-secret"},
             "turn_invalid"),
            ("no credentials", {"turn_key_id": "synthetic-key",
                                "turn_api_token": "synthetic-secret"}, "turn_unavailable"),
        ]
        for label, user_input, error in cases:
            with self.subTest(label):
                if label == "unreachable":
                    await self.bridge.stop()
                result = await flow.async_init(DOMAIN, context={"source": "user"})
                result = await flow.async_configure(result["flow_id"], user_input)
                self.assertEqual(result["errors"], {"base": error})
                # A refused or unusable key is not left on the bridge.
                self.assertEqual((self.bridge.webrtc_config["enabled"],
                                  self.bridge.webrtc_config["key_id"]), (False, ""))
                flow.async_abort(result["flow_id"])
                if label == "unreachable":
                    await self.bridge.start()
        self.bridge.turn_response = {"ice_servers": [SERVER], "expires_in": 1800}
        entry = await self.setup_bridge(" synthetic-key ", "synthetic-secret")
        self.assertEqual(dict(entry.data), {"turn_key_id": "synthetic-key",
                                            "turn_api_token": "synthetic-secret"})
        self.assertEqual(self.bridge.webrtc_config, TURN)
        self.assertNotIn("synthetic-secret", json.dumps(
            [state.as_dict() for state in self.hass.states.async_all()], default=str))

    async def test_reconfigure_keeps_or_replaces_the_token_and_turns_turn_off(self):
        self.bridge.turn_response = {"ice_servers": [SERVER], "expires_in": 1800}
        entry = await self.setup_bridge("synthetic-key", "synthetic-secret")
        cam = await self.create_entry()
        flow = self.hass.config_entries.flow

        async def reconfigure(**values):
            result = await flow.async_init(
                DOMAIN, context={"source": "reconfigure", "entry_id": entry.entry_id})
            self.assertEqual(result["step_id"], "reconfigure")
            fields = {field["name"]: field for field in _fields(result)}
            self.assertNotIn("synthetic-secret", json.dumps(fields))
            result = await flow.async_configure(result["flow_id"], values)
            await self.hass.async_block_till_done()
            return result

        result = await reconfigure(turn_key_id="second-key")
        self.assertEqual(result["reason"], "reconfigure_successful")
        self.assertTrue(all((await _translated(
            self.hass, "config", "abort.reconfigure_successful")).values()))
        self.assertEqual(entry.data["turn_api_token"], "synthetic-secret")
        self.assertEqual(self.bridge.webrtc_config["key_id"], "second-key")
        self.bridge.status_override = 503
        result = await reconfigure(turn_key_id="third-key")
        self.assertEqual(result["errors"], {"base": "cannot_connect"})
        flow.async_abort(result["flow_id"])
        self.bridge.status_override = None
        self.bridge.turn_response = None
        result = await reconfigure(turn_key_id="third-key", turn_api_token="third-secret")
        self.assertEqual(result["errors"], {"base": "turn_unavailable"})
        flow.async_abort(result["flow_id"])
        self.bridge.turn_response = {"ice_servers": [SERVER], "expires_in": 1800}
        # The bridge gets the configured key back.
        self.assertEqual(self.bridge.webrtc_config,
                         {**TURN, "key_id": "second-key"})
        self.assertEqual(entry.data["turn_key_id"], "second-key")
        result = await reconfigure(turn_key_id="")
        self.assertEqual(result["reason"], "reconfigure_successful")
        self.assertEqual(dict(entry.data), {"turn_key_id": "", "turn_api_token": ""})
        self.assertEqual(self.bridge.webrtc_config, TURN_OFF)
        self.assertEqual(entry.state, ConfigEntryState.LOADED)
        self.assertIn(HOST, self.bridge.cameras)
        self.assertEqual(self.state(cam, "sensor", "session").state, "supervising")


class CameraFlowTests(HassTestCase):
    async def test_add_camera_lists_discovered_cameras_and_starts_only_the_chosen_one(self):
        await self.setup_bridge()
        self.bridge.discovered = [HOST, OTHER_HOST]
        result = await self.camera_flow()
        self.assertEqual((result["type"], result["step_id"]), ("form", "user"))
        self.assertEqual(result["errors"], {})
        host = next(field for field in _fields(result) if field["name"] == "host")
        self.assertEqual(host["selector"]["select"]["options"], [HOST, OTHER_HOST])
        self.assertTrue(host["selector"]["select"]["custom_value"])
        self.assertEqual(self.bridge.cameras, {})  # discovery starts nothing
        result = await self.hass.config_entries.subentries.async_configure(
            result["flow_id"], {"name": "Cuisine", "host": OTHER_HOST})
        self.assertEqual(result["type"], "create_entry")
        self.assertEqual((result["title"], result["data"]), ("Cuisine", {
            "host": OTHER_HOST, "stream_name": "netvue_192_168_10_3", "quality": "hd"}))
        await self.hass.async_block_till_done()
        self.assertEqual(list(self.bridge.cameras), [OTHER_HOST])
        self.assertEqual(self.bridge.cameras[OTHER_HOST]["stream_name"], "netvue_192_168_10_3")

    async def test_a_discovered_camera_is_named_after_its_serial_number(self):
        await self.setup_bridge()
        self.bridge.discovered = [{"host": OTHER_HOST, "metadata": {"serial_number": "AB12CD34"}}]
        result = await self.camera_flow({"name": "Cuisine", "host": OTHER_HOST})
        self.assertEqual(result["data"], {"host": OTHER_HOST, "stream_name": "netvue_ab12cd34",
                                          "quality": "hd", "serial_number": "AB12CD34"})
        await self.hass.async_block_till_done()
        self.assertEqual(self.bridge.cameras[OTHER_HOST]["stream_name"], "netvue_ab12cd34")
        # The same camera, typed at another address, is already configured.
        self.bridge.discovered = [{"host": HOST, "metadata": {"serial_number": "AB12CD34"}}]
        result = await self.camera_flow({"name": "Encore", "host": HOST})
        self.assertEqual(result["errors"], {"base": "already_configured"})

    async def test_typed_address_is_validated_and_duplicates_refused(self):
        cam = await self.create_entry()
        self.bridge.discovered = [HOST]  # already configured: not offered
        result = await self.camera_flow()
        self.assertEqual(result["errors"], {"base": "no_cameras"})
        host = next(field for field in _fields(result) if field["name"] == "host")
        self.assertEqual(host["selector"]["select"]["options"], [])
        for user_input, error in (
            ({"name": "Cam", "host": "8.8.8.8"}, "invalid_host"),
            ({"name": "Cam", "host": "not-an-ip"}, "invalid_host"),
            ({"name": "Cam", "host": "192.168.10.999"}, "invalid_host"),
            ({"name": "   ", "host": OTHER_HOST}, "invalid_name"),
            ({"name": "Cam", "host": HOST}, "already_configured"),
        ):
            with self.subTest(**user_input):
                result = await self.hass.config_entries.subentries.async_configure(
                    result["flow_id"], user_input)
                self.assertEqual(result["errors"], {"base": error})
        self.assertEqual(list(cam.entry.subentries), [cam.id])
        self.assertEqual(list(self.bridge.cameras), [HOST])

    async def test_discovery_failure_still_allows_a_typed_address(self):
        await self.setup_bridge()
        self.bridge.status_override = 409  # a discovery already in progress
        result = await self.camera_flow()
        self.assertEqual(result["errors"], {"base": "discovery_failed"})
        self.bridge.status_override = None
        result = await self.hass.config_entries.subentries.async_configure(
            result["flow_id"], {"name": "Garage", "host": f" {HOST} "})
        self.assertEqual(result["type"], "create_entry")
        await self.hass.async_block_till_done()
        self.assertIn(HOST, self.bridge.cameras)

    async def test_reconfigure_moves_the_session_and_keeps_the_entities_and_stream(self):
        cam = await self.create_entry(name="Salon")
        await self.create_entry(host="192.168.10.4", name="Other")
        before = self.entity_id(cam, "camera")
        manager = self.hass.config_entries.subentries
        result = await manager.async_init((cam.entry.entry_id, "camera"),
                                          context={"source": "reconfigure", "subentry_id": cam.id})
        self.assertEqual(result["step_id"], "reconfigure")
        result = await manager.async_configure(
            result["flow_id"], {"name": "Salon", "host": "192.168.10.4"})
        self.assertEqual(result["errors"], {"base": "already_configured"})
        result = await manager.async_configure(
            result["flow_id"], {"name": "Séjour", "host": OTHER_HOST})
        self.assertEqual(result["reason"], "reconfigure_successful")
        self.assertTrue(all((await _translated(
            self.hass, "config_subentries", "camera.abort.reconfigure_successful")).values()))
        await self.hass.async_block_till_done()
        self.assertEqual(cam.entry.state, ConfigEntryState.LOADED)
        self.assertEqual(sorted(self.bridge.cameras), [OTHER_HOST, "192.168.10.4"])
        # Frigate keeps reading the camera's stream.
        self.assertEqual(self.bridge.cameras[OTHER_HOST]["stream_name"], STREAM_NAME)
        self.assertEqual(self.entity_id(cam, "camera"), before)
        device = dr.async_get(self.hass).async_get_device_by_identifier((DOMAIN, cam.id), cam.entry.entry_id)
        self.assertEqual(device.name, "Séjour")
        entity = camera.get_camera_from_entity_id(self.hass, before)
        self.assertEqual(await entity.stream_source(), f"rtsp://127.0.0.1:8554/{STREAM_NAME}")
        # A new camera at the address left gets a stream of its own.
        await self.create_entry(name="Nouvelle")
        self.assertEqual(self.bridge.cameras[HOST]["stream_name"], f"{STREAM_NAME}_2")

    async def test_quality_change_restarts_the_session_in_that_quality(self):
        cam = await self.create_entry(name="Entrée")
        before = self.entity_id(cam, "camera")
        manager = self.hass.config_entries.subentries

        async def reconfigure(quality):
            result = await manager.async_init(
                (cam.entry.entry_id, "camera"),
                context={"source": "reconfigure", "subentry_id": cam.id})
            quality_field = next(field for field in _fields(result) if field["name"] == "quality")
            self.assertEqual(quality_field["selector"]["select"]["options"], ["hd", "sd"])
            result = await manager.async_configure(
                result["flow_id"], {"name": "Entrée", "host": HOST, "quality": quality})
            self.assertEqual(result["reason"], "reconfigure_successful")
            await self.hass.async_block_till_done()

        self.bridge.added.clear()
        await reconfigure("sd")
        self.assertEqual(self.bridge.cameras[HOST]["quality"], "sd")
        await reconfigure("hd")
        self.assertEqual(self.bridge.cameras[HOST]["quality"], "hd")
        # HD is the bridge default: a bridge older than the setting still accepts it.
        self.assertEqual([body.get("quality") for body in self.bridge.added], ["sd", None])
        self.assertEqual(self.entity_id(cam, "camera"), before)
        self.assertEqual(self.state(cam, "sensor", "session").state, "supervising")

    async def test_removed_camera_loses_its_session_device_and_entities(self):
        cam = await self.create_entry()
        other = await self.create_entry(host=OTHER_HOST, name="Other")
        camera_entity = self.entity_id(cam, "camera")
        self.hass.config_entries.async_remove_subentry(cam.entry, cam.id)
        await self.hass.async_block_till_done()
        self.assertEqual(list(self.bridge.cameras), [OTHER_HOST])
        self.assertIsNone(self.hass.states.get(camera_entity))
        self.assertIsNone(er.async_get(self.hass).async_get(camera_entity))
        self.assertIsNone(dr.async_get(self.hass).async_get_device_by_identifier((DOMAIN, cam.id), cam.entry.entry_id))
        self.assertEqual(self.state(other, "sensor", "session").state, "supervising")


class EntityTests(HassTestCase):
    async def test_entities_device_and_initial_states(self):
        cam = await self.create_entry(name="Salon")
        entities = er.async_entries_for_config_entry(er.async_get(self.hass), cam.entry.entry_id)
        self.assertEqual(sorted((e.domain, e.unique_id.removeprefix(cam.id)) for e in entities
                                if e.config_subentry_id == cam.id), ENTITY_SUFFIXES)
        # The other one is the bridge's.
        self.assertEqual([e.config_subentry_id for e in entities if e.config_subentry_id != cam.id],
                         [None])
        devices = {d.config_subentry_id: d for d in dr.async_entries_for_config_entry(
            dr.async_get(self.hass), cam.entry.entry_id)}
        self.assertEqual(devices.keys(), {cam.id, None})
        self.assertEqual((devices[cam.id].name, devices[cam.id].manufacturer), ("Salon", "Netvue"))
        self.assertEqual(devices[cam.id].via_device_id, devices[None].id)
        self.assertEqual(self.state(cam, "binary_sensor", "unavailable").state, "off")
        self.assertEqual(self.state(cam, "sensor", "session").state, "supervising")
        self.assertEqual(self.state(cam, "sensor", "diagnostic").state, "healthy")
        # Restarting a supervised session stops it first, to reconnect from scratch.
        await self.hass.services.async_call("button", "press", {
            "entity_id": self.entity_id(cam, "button", "restart")}, blocking=True)
        self.assertIn(("POST", f"/api/v1/cameras/{HOST}/stop"), self.bridge.requests)
        self.assertEqual(self.bridge.cameras[HOST]["state"], "supervising")
        entity = camera.get_camera_from_entity_id(self.hass, self.entity_id(cam, "camera"))
        self.assertEqual(await entity.stream_source(), f"rtsp://127.0.0.1:8554/{STREAM_NAME}")
        self.assertEqual(entity.stream_options["rtsp_transport"], "tcp")

    async def test_bridge_device_version_and_connectivity(self):
        cam = await self.create_entry()
        entry_id = cam.entry.entry_id
        devices = dr.async_get(self.hass)
        bridge = devices.async_get_device_by_identifier((DOMAIN, f"{entry_id}_bridge"), entry_id)
        self.assertEqual((bridge.name, bridge.sw_version, bridge.config_subentry_id),
                         ("Netvue Bridge", "dev", None))
        self.assertEqual(self.device_of(cam).via_device_id, bridge.id)
        entity_id = er.async_get(self.hass).async_get_entity_id(
            "binary_sensor", DOMAIN, f"{entry_id}_bridge_connectivity")
        entity = er.async_get(self.hass).async_get(entity_id)
        self.assertEqual((entity.device_id, entity.entity_category, entity.original_device_class),
                         (bridge.id, "diagnostic", "connectivity"))
        state = self.hass.states.get(entity_id)
        self.assertEqual((state.state, state.name), ("on", "Netvue Bridge Connectivity"))

        self.bridge.version = {"version": "0123abc", "revision": BRIDGE_REVISION}
        await self.refresh()
        self.assertEqual(devices.async_get(bridge.id).sw_version, "0123abc")
        await self.bridge.stop()
        await self.refresh()
        self.assertEqual(self.hass.states.get(entity_id).state, "off")
        # The last version known is kept.
        self.assertEqual(devices.async_get(bridge.id).sw_version, "0123abc")
        await self.bridge.start()
        await self.refresh()
        self.assertEqual(self.hass.states.get(entity_id).state, "on")

    def device_of(self, cam: Camera):
        return dr.async_get(self.hass).async_get_device_by_identifier(
            (DOMAIN, cam.id), cam.entry.entry_id)

    async def test_the_diagnosis_is_written_only_when_it_changes(self):
        cam = await self.create_entry()
        health = {"state": "connected", "last_frame_at": "2026-12-09T10:00:00Z",
                  "reconnection_count": 1, "downtime_seconds": 2.5}
        self.bridge.cameras[HOST]["health"] = health
        await self.refresh()
        written = self.state(cam, "sensor", "diagnostic")
        self.assertEqual(written.attributes["reconnection_count"], 1)
        # A new frame and more downtime at the next poll: nothing to write.
        health.update(last_frame_at="2026-12-09T10:00:30Z", downtime_seconds=3.5)
        await self.refresh()
        self.assertEqual(self.state(cam, "sensor", "diagnostic").last_updated,
                         written.last_updated)
        health.update(reconnection_count=2)
        await self.refresh()
        self.assertEqual(
            self.state(cam, "sensor", "diagnostic").attributes["reconnection_count"], 2)

    async def test_the_retired_rtsp_stream_sensor_is_removed(self):
        cam = await self.create_entry()
        entities = er.async_get(self.hass)
        item = entities.async_get_or_create(
            "binary_sensor", DOMAIN, f"{cam.id}_rtsp", config_entry=cam.entry,
            config_subentry_id=cam.id)
        await self.hass.config_entries.async_reload(cam.entry.entry_id)
        await self.hass.async_block_till_done()
        self.assertIsNone(entities.async_get(item.entity_id))
        self.assertIsNotNone(self.state(cam, "binary_sensor", "unavailable"))

    async def test_camera_image_and_badge(self):
        cam = await self.create_entry()
        entity_id = self.entity_id(cam, "camera")
        source = _jpeg()
        with patch("custom_components.netvue_local.camera.async_get_stream_image",
                   new=AsyncMock(return_value=source)) as get_image:
            full = await camera.async_get_image(self.hass, entity_id)
            badge = await camera.async_get_image(self.hass, entity_id, width=80, height=80)
        self.assertEqual(full.content, source)
        with Image.open(BytesIO(badge.content)) as image:
            self.assertEqual(image.size, (80, 80))
        self.assertEqual(get_image.await_count, 2)

    async def test_thumbnails_come_from_the_sub_stream(self):
        cam = await self.create_entry()
        self.bridge.cameras[HOST]["sub_stream"] = {"state": "connected"}
        await self.refresh()
        entity_id = self.entity_id(cam, "camera")
        with (
            # Home Assistant's FFmpeg, as set up for the integration.
            patch("homeassistant.components.ffmpeg.ImageFrame.get_image",
                  new=AsyncMock(return_value=_jpeg((640, 360)))) as sub_stream,
            patch("custom_components.netvue_local.camera.async_get_stream_image",
                  new=AsyncMock(return_value=_jpeg((1920, 1080)))) as main_stream,
        ):
            await camera.async_get_image(self.hass, entity_id, width=320, height=180)
            await camera.async_get_image(self.hass, entity_id)
        sub_stream.assert_awaited_once_with(
            f"-rtsp_transport tcp -i rtsp://127.0.0.1:8554/{STREAM_NAME}_sd",
            output_format="mjpeg", extra_cmd=None)
        main_stream.assert_awaited_once()

    async def test_a_thumbnail_falls_back_to_the_main_stream(self):
        cam = await self.create_entry()
        self.bridge.cameras[HOST]["sub_stream"] = {"state": "connected"}
        await self.refresh()
        entity_id = self.entity_id(cam, "camera")
        with (
            # The sub-stream dropped since the last poll: FFmpeg gives no image.
            patch("homeassistant.components.ffmpeg.ImageFrame.get_image",
                  new=AsyncMock(return_value=b"")),
            patch("custom_components.netvue_local.camera.async_get_stream_image",
                  new=AsyncMock(return_value=_jpeg((1920, 1080)))) as main_stream,
        ):
            badge = await camera.async_get_image(self.hass, entity_id, width=80, height=80)
        main_stream.assert_awaited_once()
        with Image.open(BytesIO(badge.content)) as image:
            self.assertEqual(image.size, (80, 80))

    async def test_camera_image_unavailable_raises_instead_of_fake_image(self):
        cam = await self.create_entry()
        entity_id = self.entity_id(cam, "camera")
        with patch("custom_components.netvue_local.camera.async_get_stream_image",
                   new=AsyncMock(return_value=None)):
            with self.assertRaises(HomeAssistantError):
                await camera.async_get_image(self.hass, entity_id)
        self.rtsp_available = False
        await self.refresh()
        with self.assertRaises(HomeAssistantError):
            await camera.async_get_image(self.hass, entity_id)

    async def test_rtsp_loss_marks_camera_unavailable_and_recovers(self):
        cam = await self.create_entry()
        self.rtsp_available = False
        await self.refresh()
        self.assertEqual(self.state(cam, "camera").state, "unavailable")
        self.assertEqual(self.state(cam, "binary_sensor", "unavailable").state, "on")
        self.assertEqual(self.state(cam, "sensor", "diagnostic").state, "stream_unavailable")
        self.rtsp_available = True
        await self.refresh()
        self.assertNotEqual(self.state(cam, "camera").state, "unavailable")
        self.assertEqual(self.state(cam, "sensor", "diagnostic").state, "healthy")

    async def test_a_lost_sub_stream_reports_frigate_detection_unavailable(self):
        cam = await self.create_entry()
        detection = self.entity_id(cam, "binary_sensor", "detection")
        # Without a sub-stream (older bridge or NETVUE_SUB_STREAM=0) nothing is claimed.
        self.assertEqual(self.hass.states.get(detection).state, "unknown")
        camera = self.bridge.cameras["192.168.10.2"]
        for sub_stream, expected in (("connected", "off"), ("unavailable", "on"),
                                     ("connecting", "off")):
            camera["sub_stream"] = {"state": sub_stream}
            await self.refresh()
            self.assertEqual(self.hass.states.get(detection).state, expected, sub_stream)
        # The main stream and its camera are unaffected.
        camera["sub_stream"] = {"state": "unavailable", "error": "Camera refused the session"}
        await self.refresh()
        self.assertEqual(self.state(cam, "binary_sensor", "unavailable").state, "off")

    async def test_sd_only_detection_follows_the_one_stream(self):
        cam = await self.create_entry()
        detection = self.entity_id(cam, "binary_sensor", "detection")
        camera = self.bridge.cameras["192.168.10.2"]
        camera["quality"] = "sd"
        subentry = cam.entry.subentries[cam.id]
        self.hass.config_entries.async_update_subentry(
            cam.entry, subentry, data={**subentry.data, "quality": "sd"})
        await self.hass.async_block_till_done()
        await self.refresh()
        self.assertEqual(self.hass.states.get(detection).state, "off")
        self.rtsp_available = False
        await self.refresh()
        self.assertEqual(self.hass.states.get(detection).state, "on")

    async def test_bridge_outage_is_logged_once_and_does_not_hide_a_live_stream(self):
        cam = await self.create_entry()
        await self.bridge.stop()
        with self.assertLogs("custom_components.netvue_local", "WARNING") as logs:
            await self.refresh()
            await self.refresh()
        self.assertEqual(len(logs.output), 1)
        self.assertIn("Netvue bridge unavailable", logs.output[0])
        self.assertEqual(cam.entry.state, ConfigEntryState.LOADED)
        self.assertEqual(self.state(cam, "sensor", "session").state, "unavailable")
        self.assertEqual(self.state(cam, "button", "restart").state, "unavailable")
        self.assertEqual(self.state(cam, "sensor", "diagnostic").state, "bridge_unavailable")
        self.assertEqual(self.state(cam, "binary_sensor", "unavailable").state, "off")
        self.assertNotEqual(self.state(cam, "camera").state, "unavailable")
        await self.bridge.start()
        await self.refresh()
        self.assertEqual(self.state(cam, "sensor", "session").state, "supervising")
        self.assertEqual(self.state(cam, "sensor", "diagnostic").state, "healthy")

    async def test_failed_session_is_diagnosed_not_restarted_and_button_restarts_it(self):
        cam = await self.create_entry()
        self.bridge.cameras[HOST].update(
            state="failed", error="Camera authentication rejected [authentication]")
        await self.refresh()
        session = self.state(cam, "sensor", "session")
        self.assertEqual(session.state, "failed")
        self.assertEqual(session.attributes["error"],
                         "Camera authentication rejected [authentication]")
        diagnostic = self.state(cam, "sensor", "diagnostic")
        self.assertEqual(diagnostic.state, "authentication_failed")
        self.assertIn("authentication", diagnostic.attributes["details"])
        self.assertNotIn(("POST", f"/api/v1/cameras/{HOST}/start"), self.bridge.requests)
        button = self.entity_id(cam, "button", "restart")
        self.assertNotEqual(self.hass.states.get(button).state, "unavailable")

        self.bridge.status_override = 503
        with self.assertRaises(HomeAssistantError) as raised:
            await self.hass.services.async_call(
                "button", "press", {"entity_id": button}, blocking=True)
        self.assertEqual(raised.exception.translation_key, "restart_failed")
        self.assertIn("HTTP 503", raised.exception.translation_placeholders["error"])
        self.bridge.status_override = None
        await self.hass.services.async_call(
            "button", "press", {"entity_id": button}, blocking=True)
        await self.hass.async_block_till_done()
        self.assertEqual(self.state(cam, "sensor", "session").state, "supervising")
        self.assertEqual(self.bridge.requests.count(
            ("POST", f"/api/v1/cameras/{HOST}/start")), 2)

    async def test_restart_button_follows_session_state(self):
        cam = await self.create_entry()
        self.assertEqual(self.state(cam, "button", "restart").state, "unknown")
        self.bridge.cameras[HOST]["state"] = "stopping"
        await self.refresh()
        self.assertEqual(self.state(cam, "button", "restart").state, "unavailable")
        self.bridge.cameras[HOST]["state"] = "stopped"
        await self.refresh()
        self.assertEqual(self.state(cam, "sensor", "diagnostic").state, "session_stopped")
        self.assertEqual(self.state(cam, "button", "restart").state, "unknown")

    async def test_diagnostics_hide_secrets_and_addresses(self):
        self.bridge.turn_response = {"ice_servers": [SERVER], "expires_in": 1800}
        await self.setup_bridge("synthetic-key", "synthetic-secret")
        cam = await self.create_entry(name="Salon")
        self.bridge.cameras[HOST]["metadata"] = {"serial_number": "test-serial",
                                                 "wifi_ssid": "test-ssid"}
        await self.refresh()
        diagnostics = await async_get_config_entry_diagnostics(self.hass, cam.entry)
        text = json.dumps(diagnostics)
        for secret in ("synthetic-key", "synthetic-secret", HOST, "test-serial", "test-ssid",
                       "temporary-password"):
            self.assertNotIn(secret, text)
        self.assertEqual(diagnostics["turn"], {"configured": True, "servers_offered": 1})
        self.assertEqual(diagnostics["bridge_version"], "dev")
        self.assertEqual(diagnostics["cameras"][cam.id]["title"], "Salon")
        self.assertEqual(diagnostics["cameras"][cam.id]["session"]["state"], "supervising")


class LifecycleTests(HassTestCase):
    async def test_harness_never_opens_ha_listeners(self):
        await self.create_entry()
        self.assertIsNone(self.hass.http._server)
        self.assertNotIn("zeroconf", self.hass.config.components)

    async def test_setup_retries_when_bridge_is_down_then_loads_on_reload(self):
        cam = await self.create_entry()
        await self.bridge.stop()
        await self.hass.config_entries.async_reload(cam.entry.entry_id)
        await self.hass.async_block_till_done()
        self.assertEqual(cam.entry.state, ConfigEntryState.SETUP_RETRY)
        diagnostics = await async_get_config_entry_diagnostics(self.hass, cam.entry)
        self.assertFalse(diagnostics["loaded"])
        self.assertEqual(diagnostics["cameras"], {cam.id: {"title": "Test", "host": "**REDACTED**"}})
        await self.bridge.start()
        await self.hass.config_entries.async_reload(cam.entry.entry_id)
        await self.hass.async_block_till_done()
        self.assertEqual(cam.entry.state, ConfigEntryState.LOADED)
        self.assertEqual(self.state(cam, "sensor", "session").state, "supervising")

    async def test_reload_and_unload_keep_the_bridge_sessions(self):
        cam = await self.create_entry()
        before = self.entity_id(cam, "camera")
        self.bridge.requests.clear()
        await self.hass.config_entries.async_reload(cam.entry.entry_id)
        await self.hass.async_block_till_done()
        self.assertEqual(cam.entry.state, ConfigEntryState.LOADED)
        self.assertEqual(self.entity_id(cam, "camera"), before)
        # The camera's and the bridge connectivity.
        self.assertEqual(len(er.async_entries_for_config_entry(
            er.async_get(self.hass), cam.entry.entry_id)), 10)
        self.assertFalse([r for r in self.bridge.requests if "/cameras" in r[1]])
        self.assertTrue(await self.hass.config_entries.async_unload(cam.entry.entry_id))
        self.assertEqual(list(self.bridge.cameras), [HOST])

    async def test_removing_the_integration_stops_every_session(self):
        cam = await self.create_entry()
        await self.create_entry(host=OTHER_HOST, name="Other")
        entry_id = cam.entry.entry_id
        await self.hass.config_entries.async_remove(entry_id)
        await self.hass.async_block_till_done()
        self.assertEqual(self.bridge.cameras, {})
        self.assertEqual(er.async_entries_for_config_entry(er.async_get(self.hass), entry_id), [])
        self.assertEqual(dr.async_entries_for_config_entry(dr.async_get(self.hass), entry_id), [])
        self.assertEqual(self.hass.states.async_entity_ids("camera"), [])

    async def test_bridge_restart_gets_turn_back(self):
        self.bridge.turn_response = {"ice_servers": [SERVER], "expires_in": 1800}
        await self.setup_bridge("synthetic-key", "synthetic-secret")
        await self.create_entry()
        await self.create_entry(host=OTHER_HOST)
        coordinator = self.bridge_entry.runtime_data
        # The bridge restarts its cameras, from its cameras file, but not TURN; without
        # the file (NETVUE_CAMERAS_FILE unset), Home Assistant adds them again.
        for cameras_file in (True, False):
            with self.subTest(cameras_file=cameras_file):
                self.bridge.restart()
                if not cameras_file:
                    self.bridge.cameras.clear()
                self.bridge.requests.clear()
                with self.assertNoLogs("custom_components.netvue_local", "WARNING"):
                    await self.refresh()
                self.assertEqual(sorted(self.bridge.cameras), [HOST, OTHER_HOST])
                self.assertEqual(self.bridge.webrtc_config, TURN)
                self.assertEqual(coordinator.turn.usable(), (RTCIceServer.from_dict(SERVER),))
                # TURN on the bridge: nothing is sent again.
                await self.refresh()
                self.assertEqual(
                    self.bridge.requests.count(("PUT", "/api/v1/webrtc/config")), 1)

    async def test_turn_refused_by_a_restarted_bridge_is_sent_once(self):
        self.bridge.turn_response = {"ice_servers": [SERVER], "expires_in": 1800}
        await self.setup_bridge("synthetic-key", "synthetic-secret")
        cam = await self.create_entry()
        self.bridge.restart()
        self.bridge.turn_refused = True
        self.bridge.requests.clear()
        with self.assertLogs("custom_components.netvue_local", "WARNING"):
            await self.refresh()
        await self.refresh()
        await self.refresh()
        self.assertEqual(self.bridge.requests.count(("PUT", "/api/v1/webrtc/config")), 1)
        self.assertEqual(self.state(cam, "sensor", "session").state, "supervising")

    async def test_turn_failing_once_on_a_restarted_bridge_is_sent_again(self):
        self.bridge.turn_response = {"ice_servers": [SERVER], "expires_in": 1800}
        await self.setup_bridge("synthetic-key", "synthetic-secret")
        await self.create_entry()
        coordinator = self.bridge_entry.runtime_data
        self.bridge.restart()
        self.bridge.turn_errors = 1
        self.bridge.requests.clear()
        with self.assertLogs("custom_components.netvue_local", "WARNING"):
            await self.refresh()
        self.assertEqual(self.bridge.webrtc_config["enabled"], False)
        await self.refresh()
        self.assertEqual(self.bridge.requests.count(("PUT", "/api/v1/webrtc/config")), 2)
        self.assertEqual(coordinator.turn.usable(), (RTCIceServer.from_dict(SERVER),))

    async def test_a_poll_between_a_camera_removal_and_the_reload(self):
        await self.create_entry()
        other = await self.create_entry(host=OTHER_HOST, name="Other")
        coordinator = self.bridge_entry.runtime_data
        # The reload the removal schedules has not run yet.
        with patch.object(self.hass.config_entries, "async_schedule_reload") as reload:
            self.hass.config_entries.async_remove_subentry(other.entry, other.id)
        reload.assert_called_once_with(other.entry.entry_id)
        await coordinator.async_refresh()
        self.assertTrue(coordinator.last_update_success)
        await self.hass.config_entries.async_reload(other.entry.entry_id)
        await self.hass.async_block_till_done()
        self.assertEqual(list(self.bridge.cameras), [HOST])

    async def test_an_outdated_bridge_raises_a_repair_until_it_is_updated(self):
        cam = await self.create_entry()
        issues = ir.async_get(self.hass)
        self.assertIsNone(issues.async_get_issue(DOMAIN, "bridge_outdated"))
        for version in ({}, {"version": "0.17.0", "revision": BRIDGE_REVISION - 1}):
            with self.subTest(version=version):
                self.bridge.version = version
                await self.refresh()
                issue = issues.async_get_issue(DOMAIN, "bridge_outdated")
                self.assertEqual((issue.translation_key, issue.config_entry_id, issue.severity),
                                 ("bridge_outdated", cam.entry.entry_id, ir.IssueSeverity.WARNING))
                self.assertTrue(all((await _translated(
                    self.hass, "issues", "bridge_outdated.description")).values()))
        diagnostics = await async_get_config_entry_diagnostics(self.hass, cam.entry)
        self.assertEqual(diagnostics["bridge_version"], "0.17.0")
        # Unreachable: the bridge's version is unknown, the repair stays.
        await self.bridge.stop()
        await self.refresh()
        self.assertIsNotNone(issues.async_get_issue(DOMAIN, "bridge_outdated"))
        await self.bridge.start()
        # A newer bridge suits too.
        self.bridge.version = {"version": "0.18.0", "revision": BRIDGE_REVISION + 1}
        await self.refresh()
        self.assertIsNone(issues.async_get_issue(DOMAIN, "bridge_outdated"))

    async def test_unconfigured_bridge_session_is_stopped(self):
        await self.create_entry()
        self.bridge.cameras[OTHER_HOST] = {
            "host": OTHER_HOST, "stream_name": "netvue_192_168_10_3",
            "rtsp_url": "rtsp://127.0.0.1:8554/netvue_192_168_10_3", "state": "supervising"}
        await self.refresh()
        self.assertEqual(list(self.bridge.cameras), [HOST])

    async def test_bridge_session_under_another_stream_is_restarted_under_the_camera_one(self):
        cam = await self.create_entry()
        self.bridge.cameras[HOST].update(stream_name="other_name",
                                         rtsp_url="rtsp://127.0.0.1:8554/other_name")
        await self.refresh()
        self.assertEqual(self.bridge.cameras[HOST]["stream_name"], STREAM_NAME)
        self.assertEqual(self.state(cam, "sensor", "diagnostic").state, "healthy")

    async def test_bridge_answer_inconsistent_with_the_camera_is_reported(self):
        cam = await self.create_entry()
        self.bridge.cameras[HOST]["rtsp_url"] = "rtsp://127.0.0.1:8554/other_name"
        await self.refresh()
        self.assertEqual(self.state(cam, "sensor", "diagnostic").state, "bridge_unavailable")
        self.assertIn("inconsistent", self.state(cam, "sensor", "diagnostic")
                      .attributes["details"])


class AddressChangeTests(HassTestCase):
    """A camera is known by its serial number, and followed when its address changes."""

    NEW_HOST = "192.168.10.9"
    UNREACHABLE = {"state": "unavailable", "reconnection_count": 3, "downtime_seconds": 40}

    def seen(self, host: str, serial: str) -> None:
        self.bridge.cameras[host]["metadata"] = {"serial_number": serial}

    def searches(self) -> int:
        return self.bridge.requests.count(("POST", "/api/v1/discovery"))

    async def test_a_serial_number_learnt_later_does_not_rename_the_stream(self):
        cam = await self.create_entry(name="Garage")
        self.seen(HOST, "SN-GARAGE")
        await self.refresh()
        data = cam.entry.subentries[cam.id].data
        self.assertEqual((data["serial_number"], data["stream_name"]), ("SN-GARAGE", STREAM_NAME))
        self.assertEqual(self.bridge.cameras[HOST]["stream_name"], STREAM_NAME)

    async def test_a_camera_that_got_a_new_address_is_followed_there(self):
        cam = await self.create_entry(name="Garage")
        self.seen(HOST, "SN-GARAGE")
        await self.refresh()
        self.assertEqual(cam.entry.subentries[cam.id].data["serial_number"], "SN-GARAGE")
        entity_id = self.entity_id(cam, "camera")
        # Its old address no longer answers; the LAN search finds it at another one.
        self.bridge.cameras[HOST]["health"] = self.UNREACHABLE
        self.bridge.discovered = [
            {"host": OTHER_HOST, "metadata": {"serial_number": "SN-OTHER"}},
            {"host": self.NEW_HOST, "metadata": {"serial_number": "SN-GARAGE"}},
        ]
        await self.refresh()
        subentry = cam.entry.subentries[cam.id]
        self.assertEqual((subentry.data["host"], subentry.unique_id),
                         (self.NEW_HOST, self.NEW_HOST))
        # Same stream (Frigate keeps reading it) and same entities.
        self.assertEqual(list(self.bridge.cameras), [self.NEW_HOST])
        self.assertEqual(self.bridge.cameras[self.NEW_HOST]["stream_name"], STREAM_NAME)
        self.assertEqual(subentry.data["stream_name"], STREAM_NAME)
        self.assertEqual(self.entity_id(cam, "camera"), entity_id)

    async def test_a_camera_not_found_is_searched_for_again_later(self):
        cam = await self.create_entry(name="Garage")
        self.seen(HOST, "SN-GARAGE")
        await self.refresh()
        self.bridge.requests.clear()
        self.bridge.cameras[HOST]["health"] = self.UNREACHABLE
        await self.refresh()
        await self.refresh()
        self.assertEqual(self.searches(), 1)
        self.assertEqual(cam.entry.subentries[cam.id].data["host"], HOST)
        # Found later at the address of a camera that stays: not taken.
        with patch("custom_components.netvue_local.coordinator.SEARCH_INTERVAL", 0):
            other = await self.create_entry(host=OTHER_HOST, name="Jardin")
            self.seen(OTHER_HOST, "SN-JARDIN")
            await self.refresh()
            self.bridge.requests.clear()
            self.bridge.discovered = [
                {"host": OTHER_HOST, "metadata": {"serial_number": "SN-GARAGE"}}]
            await self.refresh()
        self.assertEqual(self.searches(), 1)
        self.assertEqual(cam.entry.subentries[cam.id].data["host"], HOST)
        self.assertEqual(other.entry.subentries[other.id].data["host"], OTHER_HOST)

    async def test_reconfigure_learns_the_serial_number_again(self):
        cam = await self.create_entry(name="Garage")
        self.seen(HOST, "SN-OLD")
        await self.refresh()
        # Pointed at another camera, while the first one stays on the LAN.
        flow = await self.hass.config_entries.subentries.async_init(
            (cam.entry.entry_id, "camera"),
            context={"source": "reconfigure", "subentry_id": cam.id})
        await self.hass.config_entries.subentries.async_configure(
            flow["flow_id"], {"name": "Garage", "host": self.NEW_HOST, "quality": "hd"})
        await self.hass.async_block_till_done()
        self.seen(self.NEW_HOST, "SN-NEW")
        self.bridge.discovered = [{"host": HOST, "metadata": {"serial_number": "SN-OLD"}}]
        await self.refresh()
        await self.refresh()
        subentry = cam.entry.subentries[cam.id]
        self.assertEqual((subentry.data["host"], subentry.data["serial_number"]),
                         (self.NEW_HOST, "SN-NEW"))

    async def test_a_stopped_session_is_not_searched_for(self):
        await self.create_entry(name="Garage")
        self.bridge.requests.clear()
        self.seen(HOST, "SN-GARAGE")
        await self.refresh()
        self.bridge.cameras[HOST].update(state="stopped", health=self.UNREACHABLE)
        await self.refresh()
        self.assertEqual(self.searches(), 0)

    async def test_a_known_camera_at_a_new_address_is_not_offered_again(self):
        await self.create_entry(name="Garage")
        self.seen(HOST, "SN-GARAGE")
        await self.refresh()
        self.bridge.discovered = [
            {"host": self.NEW_HOST, "metadata": {"serial_number": "SN-GARAGE"}},
            {"host": OTHER_HOST, "metadata": {"serial_number": "SN-JARDIN"}},
        ]
        result = await self.camera_flow()
        host = next(field for field in _fields(result) if field["name"] == "host")
        self.assertEqual(host["selector"]["select"]["options"], [OTHER_HOST])

    async def test_cameras_that_swapped_addresses_are_followed(self):
        garage = await self.create_entry(name="Garage")
        jardin = await self.create_entry(host=OTHER_HOST, name="Jardin")
        self.bridge.requests.clear()
        self.seen(HOST, "SN-GARAGE")
        self.seen(OTHER_HOST, "SN-JARDIN")
        await self.refresh()
        self.assertEqual(self.searches(), 0)
        # After a router restart each answers at the other's address.
        self.seen(HOST, "SN-JARDIN")
        self.seen(OTHER_HOST, "SN-GARAGE")
        self.bridge.discovered = [
            {"host": HOST, "metadata": {"serial_number": "SN-JARDIN"}},
            {"host": OTHER_HOST, "metadata": {"serial_number": "SN-GARAGE"}},
        ]
        await self.refresh()
        self.assertEqual(garage.entry.subentries[garage.id].data["host"], OTHER_HOST)
        self.assertEqual(jardin.entry.subentries[jardin.id].data["host"], HOST)
        # The device keeps the serial number of its own camera.
        device = dr.async_get(self.hass).async_get_device_by_identifier(
            (DOMAIN, garage.id), garage.entry.entry_id)
        self.assertEqual(device.serial_number, "SN-GARAGE")
        # Each stream is freed before the other address takes it.
        self.assertEqual({host: camera["stream_name"] for host, camera in self.bridge.cameras.items()},
                         {OTHER_HOST: STREAM_NAME, HOST: "netvue_192_168_10_3"})


class MigrationTests(HassTestCase):
    async def test_per_camera_entries_become_cameras_of_one_bridge_entry(self):
        def old(host, title, **data):
            name = "netvue_" + host.replace(".", "_")
            return self.add_v1_entry({"host": host, "stream_name": name,
                                      "stream_url": f"rtsp://127.0.0.1:8554/{name}", **data},
                                     title=title)
        first = old(HOST, "Garage")
        second = old(OTHER_HOST, "Jardin", frigate_offered=True)
        dropped = old("8.8.8.8", "Invalid")
        entities, devices = er.async_get(self.hass), dr.async_get(self.hass)
        expected = {}
        for entry in (first, second, dropped):
            devices.async_get_or_create(config_entry_id=entry.entry_id,
                                        identifiers={(DOMAIN, entry.entry_id)}, name=entry.title)
            # Retired: the RTSP stream sensor and the continuous recording of 0.4.
            for domain, suffix in ENTITY_SUFFIXES + [("binary_sensor", "_rtsp"),
                                                     ("switch", "_continuous_recording")]:
                item = entities.async_get_or_create(
                    domain, DOMAIN, f"{entry.entry_id}{suffix}", config_entry=entry,
                    suggested_object_id=f"{entry.title}{suffix}")
                expected[item.entity_id] = entry, suffix
        await Store(self.hass, 1, f"{DOMAIN}.settings").async_save({
            "turn_enabled": True, "turn_key_id": "stored-key", "turn_api_token": "stored-token"})
        self.bridge.turn_response = {"ice_servers": [SERVER], "expires_in": 1800}

        self.assertTrue(await async_setup_component(self.hass, DOMAIN, {}))
        await self.hass.async_block_till_done()

        self.assertEqual(self.hass.config_entries.async_entries(DOMAIN), [first])
        self.assertEqual((first.version, first.minor_version, first.title, first.state),
                         (2, 2, "Netvue Bridge", ConfigEntryState.LOADED))
        self.assertEqual(dict(first.data), {"turn_key_id": "stored-key",
                                            "turn_api_token": "stored-token"})
        self.assertEqual({sid: (s.title, dict(s.data)) for sid, s in first.subentries.items()}, {
            first.entry_id: ("Garage", {"host": HOST, "stream_name": STREAM_NAME,
                                        "frigate_offered": False}),
            second.entry_id: ("Jardin", {"host": OTHER_HOST, "stream_name": "netvue_192_168_10_3",
                                         "frigate_offered": True}),
        })
        for entity_id, (entry, suffix) in expected.items():
            with self.subTest(entity_id):
                item = entities.async_get(entity_id)
                if entry is dropped or suffix in ("_rtsp", "_continuous_recording"):
                    self.assertIsNone(item)
                else:
                    self.assertEqual((item.config_entry_id, item.config_subentry_id),
                                     (first.entry_id, entry.entry_id))
                    self.assertIsNotNone(self.hass.states.get(entity_id))
        for entry in (first, second):
            device = devices.async_get_device_by_identifier((DOMAIN, entry.entry_id),
                                                            first.entry_id)
            self.assertEqual((device.config_entry_id, device.config_subentry_id),
                             (first.entry_id, entry.entry_id))
        self.assertEqual(devices.async_get_devices(identifiers={(DOMAIN, dropped.entry_id)}), [])
        self.assertEqual(sorted(self.bridge.cameras), [HOST, OTHER_HOST])
        self.assertEqual(self.bridge.webrtc_config["api_token"], "stored-token")
        self.assertIsNone(await Store(self.hass, 1, f"{DOMAIN}.settings").async_load())
        self.assertEqual(self.state(Camera(first, second.entry_id), "sensor", "session").state,
                         "supervising")


    async def _set_up_entry_before_0_18(self, *cameras: dict) -> ConfigEntry:
        """A bridge entry before 0.18: the bridge streams were named after the
        addresses, and Frigate followed an address change ("frigate_host": the
        address it read)."""
        entry = ConfigEntry(
            data={"turn_key_id": "", "turn_api_token": ""}, domain=DOMAIN,
            title="Netvue Bridge", version=2, minor_version=1, source="user", options={},
            unique_id=None, discovery_keys={}, subentries_data=[{
                "data": {"quality": "hd", "frigate_offered": True, **data},
                "subentry_type": "camera", "title": data["host"], "unique_id": data["host"]}
                for data in cameras])
        self.hass.config_entries._entries[entry.entry_id] = entry
        for data in cameras:
            name = "netvue_" + data["host"].replace(".", "_")
            self.bridge.cameras[data["host"]] = {
                "host": data["host"], "stream_name": name, "quality": "hd",
                "rtsp_url": f"rtsp://127.0.0.1:8554/{name}", "state": "supervising"}
        self.assertTrue(await async_setup_component(self.hass, DOMAIN, {}))
        await self.hass.async_block_till_done()
        self.assertEqual((entry.minor_version, entry.state), (2, ConfigEntryState.LOADED))
        return entry

    def _stream_names(self, entry: ConfigEntry) -> dict[str, str]:
        return {camera.data["host"]: camera.data["stream_name"]
                for camera in entry.subentries.values()}

    async def test_cameras_keep_the_stream_their_address_named(self):
        entry = await self._set_up_entry_before_0_18(
            {"host": HOST, "frigate_camera": "garage", "frigate_host": HOST})
        (camera,) = entry.subentries.values()
        self.assertEqual(dict(camera.data), {
            "host": HOST, "quality": "hd", "stream_name": STREAM_NAME,
            "frigate_offered": True, "frigate_camera": "garage"})
        # The running session, which Frigate reads, is left as it is.
        self.assertEqual(self.bridge.added, [])

    async def test_a_move_frigate_has_not_followed_keeps_the_stream_frigate_reads(self):
        # The camera moved from OTHER_HOST; Frigate still reads the stream named
        # after it, which the bridge now serves for the camera.
        entry = await self._set_up_entry_before_0_18({"host": HOST, "frigate_host": OTHER_HOST})
        self.assertEqual(self._stream_names(entry), {HOST: "netvue_192_168_10_3"})
        self.assertNotIn("frigate_host", next(iter(entry.subentries.values())).data)
        self.assertEqual(self.bridge.cameras[HOST]["stream_name"], "netvue_192_168_10_3")
        self.assertEqual(self.bridge.added, [{"host": HOST, "stream_name": "netvue_192_168_10_3"}])

    async def test_a_stream_frigate_reads_named_after_another_camera_stays_that_camera_s(self):
        # Another camera took the old address: its stream keeps its name.
        entry = await self._set_up_entry_before_0_18(
            {"host": HOST, "frigate_host": OTHER_HOST},
            {"host": OTHER_HOST, "frigate_host": OTHER_HOST})
        self.assertEqual(self._stream_names(entry),
                         {HOST: STREAM_NAME, OTHER_HOST: "netvue_192_168_10_3"})
        self.assertEqual(self.bridge.added, [])

    async def test_disabled_entries_and_a_turn_key_from_the_environment(self):
        disabled = self.add_v1_entry({"host": HOST}, title="Garage",
                                     disabled_by=ConfigEntryDisabler.USER)
        enabled = self.add_v1_entry({"host": OTHER_HOST}, title="Jardin")
        entities, devices = er.async_get(self.hass), dr.async_get(self.hass)
        device = devices.async_get_or_create(
            config_entry_id=disabled.entry_id, identifiers={(DOMAIN, disabled.entry_id)},
            disabled_by=dr.DeviceEntryDisabler.CONFIG_ENTRY)
        item = entities.async_get_or_create(
            "sensor", DOMAIN, f"{disabled.entry_id}_session", config_entry=disabled,
            disabled_by=er.RegistryEntryDisabler.CONFIG_ENTRY)
        # TURN set from the bridge's environment: Home Assistant never had the token.
        self.bridge.webrtc_config = {"enabled": True, "key_id": "env-key",
                                     "token_configured": True}
        issues = ir.async_get(self.hass)

        with self.assertLogs("custom_components.netvue_local", "WARNING") as logs:
            self.assertTrue(await async_setup_component(self.hass, DOMAIN, {}))
            await self.hass.async_block_till_done()

        self.assertIn("could not be migrated", "\n".join(logs.output))
        self.assertIn("Garage is now enabled", "\n".join(logs.output))
        self.assertEqual(self.hass.config_entries.async_entries(DOMAIN), [enabled])
        self.assertEqual(enabled.state, ConfigEntryState.LOADED)
        self.assertEqual(set(enabled.subentries), {disabled.entry_id, enabled.entry_id})
        self.assertIsNone(devices.async_get(device.id).disabled_by)
        self.assertIsNone(entities.async_get(item.entity_id).disabled_by)
        self.assertEqual(sorted(self.bridge.cameras), [HOST, OTHER_HOST])
        issue = issues.async_get_issue(DOMAIN, "turn_not_migrated")
        # Created once, by the merge: it must outlive a Home Assistant restart.
        self.assertEqual((issue.is_persistent, issue.config_entry_id), (True, enabled.entry_id))

        # Entering the key in the bridge entry clears the issue.
        self.bridge.turn_response = {"ice_servers": [SERVER], "expires_in": 1800}
        flow = self.hass.config_entries.flow
        result = await flow.async_init(
            DOMAIN, context={"source": "reconfigure", "entry_id": enabled.entry_id})
        result = await flow.async_configure(result["flow_id"], {
            "turn_key_id": "env-key", "turn_api_token": "env-secret"})
        await self.hass.async_block_till_done()
        self.assertEqual(result["reason"], "reconfigure_successful")
        self.assertIsNone(issues.async_get_issue(DOMAIN, "turn_not_migrated"))


class _FakeGo2rtc(camera.CameraWebRTCProvider):
    """Stands in for HA's go2rtc provider: same selection and ICE configuration calls."""

    def __init__(self) -> None:
        self.ice_servers = None

    @property
    def domain(self) -> str:
        return "go2rtc"

    @callback
    def async_is_supported(self, stream_source: str) -> bool:
        return stream_source.partition(":")[0] == "rtsp"

    async def async_handle_async_webrtc_offer(self, camera_entity, offer_sdp, session_id,
                                              send_message) -> None:
        config = camera_entity.async_get_webrtc_client_configuration()
        self.ice_servers = [server.to_dict() for server in config.configuration.ice_servers]
        send_message(camera.WebRTCAnswer("go2rtc-answer"))

    async def async_on_webrtc_candidate(self, session_id, candidate) -> None:
        pass

    @callback
    def async_close_session(self, session_id: str) -> None:
        pass


class WebRTCTests(HassTestCase):
    def providers(self):
        return self.hass.data.get(DATA_WEBRTC_PROVIDERS, set())

    def ice_servers(self, cam):
        entity = camera.get_camera_from_entity_id(self.hass, self.entity_id(cam, "camera"))
        config = entity.async_get_webrtc_client_configuration().to_frontend_dict()
        return config["configuration"].get("iceServers", [])

    async def test_live_webrtc_is_left_to_ha_provider_with_bridge_turn_servers(self):
        self.bridge.turn_response = {"ice_servers": [SERVER], "expires_in": 1800}
        await self.setup_bridge("synthetic-key", "synthetic-secret")
        cam = await self.create_entry()
        entity = camera.get_camera_from_entity_id(self.hass, self.entity_id(cam, "camera"))
        # No Netvue provider and no native WebRTC: without go2rtc HA falls back to HLS.
        self.assertEqual(self.providers(), set())
        self.assertIsNone(entity.webrtc_provider)
        self.assertFalse(entity._supports_native_async_webrtc)
        self.assertEqual(entity.camera_capabilities.frontend_stream_types,
                         {camera.StreamType.HLS})
        # The bridge stream carries an RTSP backchannel that HA's go2rtc relays;
        # HA shows the microphone only over WebRTC with its Labs preview enabled.
        self.assertTrue(entity.camera_entity_capabilities.two_way_audio)
        self.assertFalse(entity.camera_capabilities.two_way_audio)
        self.assertIn(SERVER, self.ice_servers(cam))

        go2rtc = _FakeGo2rtc()
        remove = camera.async_register_webrtc_provider(self.hass, go2rtc)
        await self.hass.async_block_till_done()
        self.assertIs(entity.webrtc_provider, go2rtc)
        self.assertEqual(entity.camera_capabilities.frontend_stream_types,
                         {camera.StreamType.HLS, camera.StreamType.WEB_RTC})
        messages = []
        await entity.async_handle_async_webrtc_offer("browser-offer", "live", messages.append)
        self.assertEqual(messages, [camera.WebRTCAnswer("go2rtc-answer")])
        self.assertIn(SERVER, go2rtc.ice_servers)
        # The microphone rides go2rtc's connection: no signalling of our own.
        self.assertIn("camera/webrtc/offer", self.hass.data[websocket_api.DOMAIN])
        self.assertFalse([command for command in self.hass.data.get(websocket_api.DOMAIN, {})
                          if command.startswith("netvue_local/")])
        remove()
        await self.hass.async_block_till_done()

    async def test_turn_credentials_expire_refresh_and_survive_a_failure(self):
        first = {**SERVER, "username": "first-user"}
        self.bridge.turn_response = {"ice_servers": [first], "expires_in": 60}
        now = [100.0]
        with patch("custom_components.netvue_local.turn.monotonic", side_effect=lambda: now[0]):
            await self.setup_bridge("synthetic-key", "synthetic-secret")
            cam = await self.create_entry()
            self.assertIn(first, self.ice_servers(cam))
            # Cloudflare unavailable: valid credentials stay until they expire.
            self.bridge.turn_response = None
            with self.assertLogs("custom_components.netvue_local", "WARNING") as logs:
                await self.refresh()
            self.assertIn("TURN credentials are unavailable", logs.output[0])
            self.assertNotIn("first-user", "\n".join(logs.output))
            self.assertIn(first, self.ice_servers(cam))
            now[0] = 160.0
            self.assertNotIn(first, self.ice_servers(cam))
            refreshed = {**SERVER, "username": "refreshed-user"}
            self.bridge.turn_response = {"ice_servers": [refreshed], "expires_in": 1800}
            await self.refresh()
            self.assertIn(refreshed, self.ice_servers(cam))

    async def test_invalid_ice_response_is_reported_without_credentials(self):
        cam = await self.create_entry()
        self.bridge.webrtc_config["enabled"] = True
        self.bridge.turn_response = {"ice_servers": [{**SERVER, "credential": 42}],
                                     "expires_in": 1800}
        with self.assertLogs("custom_components.netvue_local", "WARNING") as logs:
            await self.refresh()
        self.assertNotIn("temporary-user", "\n".join(logs.output))
        self.assertNotIn("turn", json.dumps(self.ice_servers(cam)))
