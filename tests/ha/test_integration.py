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
from homeassistant.config_entries import ConfigEntryDisabler, ConfigEntryState
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.storage import Store
from homeassistant.setup import async_setup_component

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
        self.assertEqual((result["title"], result["data"]),
                         ("Cuisine", {"host": OTHER_HOST, "quality": "hd"}))
        await self.hass.async_block_till_done()
        self.assertEqual(list(self.bridge.cameras), [OTHER_HOST])
        self.assertEqual(self.bridge.cameras[OTHER_HOST]["stream_name"], "netvue_192_168_10_3")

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

    async def test_reconfigure_moves_the_session_and_keeps_the_entities(self):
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
        await self.hass.async_block_till_done()
        self.assertEqual(cam.entry.state, ConfigEntryState.LOADED)
        self.assertEqual(sorted(self.bridge.cameras), [OTHER_HOST, "192.168.10.4"])
        self.assertEqual(self.entity_id(cam, "camera"), before)
        device = dr.async_get(self.hass).async_get_device_by_identifier((DOMAIN, cam.id), cam.entry.entry_id)
        self.assertEqual(device.name, "Séjour")
        entity = camera.get_camera_from_entity_id(self.hass, before)
        self.assertEqual(await entity.stream_source(),
                         "rtsp://127.0.0.1:8554/netvue_192_168_10_3")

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
        self.assertEqual(sorted((e.domain, e.unique_id.removeprefix(cam.id)) for e in entities),
                         ENTITY_SUFFIXES)
        self.assertEqual({e.config_subentry_id for e in entities}, {cam.id})
        devices = dr.async_entries_for_config_entry(dr.async_get(self.hass), cam.entry.entry_id)
        self.assertEqual([(d.name, d.manufacturer) for d in devices], [("Salon", "Netvue")])
        self.assertEqual((devices[0].config_entry_id, devices[0].config_subentry_id),
                         (cam.entry.entry_id, cam.id))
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
        self.assertEqual(len(er.async_entries_for_config_entry(
            er.async_get(self.hass), cam.entry.entry_id)), 9)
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

    async def test_bridge_restart_readds_cameras_and_restores_turn(self):
        self.bridge.turn_response = {"ice_servers": [SERVER], "expires_in": 1800}
        await self.setup_bridge("synthetic-key", "synthetic-secret")
        await self.create_entry()
        await self.create_entry(host=OTHER_HOST)
        self.bridge.restart()
        self.bridge.requests.clear()
        with self.assertNoLogs("custom_components.netvue_local", "WARNING"):
            await self.refresh()
        self.assertEqual(sorted(self.bridge.cameras), [HOST, OTHER_HOST])
        self.assertEqual(self.bridge.webrtc_config, TURN)
        self.assertEqual(self.bridge.requests.count(("PUT", "/api/v1/webrtc/config")), 1)
        # Cameras still on the bridge: nothing is sent again.
        await self.refresh()
        self.assertEqual(self.bridge.requests.count(("PUT", "/api/v1/webrtc/config")), 1)

    async def test_unconfigured_bridge_session_is_stopped(self):
        await self.create_entry()
        self.bridge.cameras[OTHER_HOST] = {
            "host": OTHER_HOST, "stream_name": "netvue_192_168_10_3",
            "rtsp_url": "rtsp://127.0.0.1:8554/netvue_192_168_10_3", "state": "supervising"}
        await self.refresh()
        self.assertEqual(list(self.bridge.cameras), [HOST])

    async def test_bridge_answer_inconsistent_with_the_camera_is_reported(self):
        cam = await self.create_entry()
        self.bridge.cameras[HOST]["stream_name"] = "other_name"
        await self.refresh()
        self.assertEqual(self.state(cam, "sensor", "diagnostic").state, "bridge_unavailable")
        self.assertIn("inconsistent", self.state(cam, "sensor", "diagnostic")
                      .attributes["details"])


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
        self.assertEqual((first.version, first.title, first.state),
                         (2, "Netvue Bridge", ConfigEntryState.LOADED))
        self.assertEqual(dict(first.data), {"turn_key_id": "stored-key",
                                            "turn_api_token": "stored-token"})
        self.assertEqual({sid: (s.title, dict(s.data)) for sid, s in first.subentries.items()}, {
            first.entry_id: ("Garage", {"host": HOST, "frigate_offered": False}),
            second.entry_id: ("Jardin", {"host": OTHER_HOST, "frigate_offered": True}),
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
        self.assertIsNotNone(issues.async_get_issue(DOMAIN, "turn_not_migrated"))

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
