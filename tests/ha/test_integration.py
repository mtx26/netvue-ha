"""Real Home Assistant tests: flows, entities, lifecycle, image, WebRTC, diagnostics.

Run from the repository root; see tests/ha/harness.py for the isolation model.
"""

import asyncio
import json
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from PIL import Image
import probatio
from homeassistant.components import camera, websocket_api
from homeassistant.components.camera.webrtc import DATA_WEBRTC_PROVIDERS
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import EVENT_COMPONENT_LOADED
from homeassistant.core import callback
from homeassistant.data_entry_flow import InvalidData
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.storage import Store

import custom_components.netvue_local as netvue_local
from custom_components.netvue_local import camera as camera_platform
from custom_components.netvue_local.bridge_api import BridgeError
from custom_components.netvue_local.const import DOMAIN, SETTINGS_STORAGE_KEY
from harness import HOST, STREAM_NAME, HassTestCase

OTHER_HOST = "192.168.10.3"


def _jpeg(size=(160, 90)) -> bytes:
    out = BytesIO()
    Image.new("RGB", size, "white").save(out, format="JPEG")
    return out.getvalue()


class _ControlledSleeper:
    def __init__(self) -> None:
        self.calls = asyncio.Queue()
        self.releases = asyncio.Queue()

    async def sleep(self, delay: float) -> None:
        self.calls.put_nowait(delay)
        await self.releases.get()


class ConfigFlowTests(HassTestCase):
    async def test_add_camera_forms_serialize_for_frontend(self):
        self.bridge.discovered = [HOST]
        flow = self.hass.config_entries.flow
        for step in ("manual", "discovery"):
            with self.subTest(step=step):
                result = await flow.async_init(DOMAIN, context={"source": "user"})
                result = await flow.async_configure(
                    result["flow_id"], {"next_step_id": step}
                )
                fields = probatio.to_field_list(
                    result["data_schema"], custom_serializer=cv.custom_serializer
                )
                json.dumps(fields)
                flow.async_abort(result["flow_id"])

    async def test_manual_flow_creates_entry_and_managed_session(self):
        flow = self.hass.config_entries.flow
        result = await flow.async_init(DOMAIN, context={"source": "user"})
        self.assertEqual((result["type"], result["step_id"]), ("menu", "user"))
        result = await flow.async_configure(result["flow_id"], {"next_step_id": "manual"})
        self.assertEqual(result["step_id"], "manual")
        result = await flow.async_configure(
            result["flow_id"], {"name": "Salon", "host": HOST})
        self.assertEqual(result["type"], "create_entry")
        self.assertEqual(result["title"], "Salon")
        self.assertEqual(result["data"], {
            "host": HOST, "stream_name": STREAM_NAME,
            "stream_url": f"rtsp://127.0.0.1:8554/{STREAM_NAME}",
        })
        await self.hass.async_block_till_done()
        entry = result["result"]
        self.assertEqual(entry.state, ConfigEntryState.LOADED)
        self.assertEqual(self.bridge.cameras[HOST]["stream_name"], STREAM_NAME)

    async def test_manual_flow_rejects_invalid_input_without_touching_bridge(self):
        flow = self.hass.config_entries.flow
        for host, name in (("8.8.8.8", "Cam"), ("not-an-ip", "Cam"), ("", "Cam"),
                           ("192.168.10.999", "Cam"), (HOST, "   ")):
            with self.subTest(host=host, name=name):
                result = await flow.async_init(DOMAIN, context={"source": "user"})
                result = await flow.async_configure(
                    result["flow_id"], {"next_step_id": "manual"})
                result = await flow.async_configure(
                    result["flow_id"], {"name": name, "host": host})
                self.assertEqual(result["type"], "form")
                self.assertEqual(result["errors"], {"base": "invalid_input"})
                flow.async_abort(result["flow_id"])
        self.assertEqual(self.hass.config_entries.async_entries(DOMAIN), [])
        self.assertEqual(self.bridge.requests, [])

    async def test_duplicate_host_is_rejected(self):
        await self.create_entry()
        flow = self.hass.config_entries.flow
        result = await flow.async_init(DOMAIN, context={"source": "user"})
        result = await flow.async_configure(result["flow_id"], {"next_step_id": "manual"})
        result = await flow.async_configure(
            result["flow_id"], {"name": "Other", "host": HOST})
        self.assertEqual(result["errors"], {"base": "already_configured"})
        self.assertEqual(len(self.hass.config_entries.async_entries(DOMAIN)), 1)

    async def test_lan_discovery_lists_cameras_and_starts_nothing_until_selected(self):
        self.bridge.discovered = [HOST, OTHER_HOST]
        flow = self.hass.config_entries.flow
        result = await flow.async_init(DOMAIN, context={"source": "user"})
        result = await flow.async_configure(result["flow_id"], {"next_step_id": "discovery"})
        self.assertEqual((result["type"], result["step_id"]), ("form", "select"))
        self.assertEqual(self.bridge.cameras, {})
        self.assertEqual(self.bridge.requests, [("POST", "/api/v1/discovery")])
        # Only discovered addresses are selectable.
        with self.assertRaises(InvalidData):
            await flow.async_configure(
                result["flow_id"], {"name": "X", "host": "192.168.10.9", "manual": False})
        result = await flow.async_configure(
            result["flow_id"], {"name": "Cuisine", "host": OTHER_HOST, "manual": False})
        self.assertEqual(result["type"], "create_entry")
        self.assertEqual(result["data"]["host"], OTHER_HOST)
        await self.hass.async_block_till_done()
        self.assertEqual(list(self.bridge.cameras), [OTHER_HOST])

    async def test_lan_discovery_hides_already_configured_hosts(self):
        await self.create_entry()
        flow = self.hass.config_entries.flow
        self.bridge.discovered = [HOST, OTHER_HOST]
        result = await flow.async_init(DOMAIN, context={"source": "user"})
        result = await flow.async_configure(result["flow_id"], {"next_step_id": "discovery"})
        self.assertEqual(result["step_id"], "select")
        with self.assertRaises(InvalidData):
            await flow.async_configure(
                result["flow_id"], {"name": "Again", "host": HOST, "manual": False})
        flow.async_abort(result["flow_id"])

        self.bridge.discovered = [HOST]
        result = await flow.async_init(DOMAIN, context={"source": "user"})
        result = await flow.async_configure(result["flow_id"], {"next_step_id": "discovery"})
        self.assertEqual(result["step_id"], "discovery")
        self.assertEqual(result["errors"], {"base": "no_new_cameras"})

    async def test_lan_discovery_errors_then_manual_fallback(self):
        flow = self.hass.config_entries.flow
        for label, prepare, error in (
            ("empty", lambda: None, "no_cameras"),
            ("http_503", lambda: setattr(self.bridge, "status_override", 503),
             "discovery_failed"),
        ):
            with self.subTest(label):
                prepare()
                result = await flow.async_init(DOMAIN, context={"source": "user"})
                result = await flow.async_configure(
                    result["flow_id"], {"next_step_id": "discovery"})
                self.assertEqual(result["step_id"], "discovery")
                self.assertEqual(result["errors"], {"base": error})
                flow.async_abort(result["flow_id"])
        self.bridge.status_override = None
        await self.bridge.stop()  # network error: connection refused
        result = await flow.async_init(DOMAIN, context={"source": "user"})
        result = await flow.async_configure(result["flow_id"], {"next_step_id": "discovery"})
        self.assertEqual(result["errors"], {"base": "discovery_failed"})
        result = await flow.async_configure(result["flow_id"], {"manual": True})
        self.assertEqual(result["step_id"], "manual")


class OptionsFlowTests(HassTestCase):
    async def test_global_settings_are_shared_restored_and_keep_token_private(self):
        entry = await self.create_entry()
        other = await self.create_entry(host=OTHER_HOST)
        result = await self._init(
            entry, "global_settings", turn_enabled=True, turn_key_id="synthetic-key",
            turn_api_token="synthetic-secret",
        )
        self.assertEqual(result["type"], "create_entry")
        await self.hass.async_block_till_done()
        self.assertNotIn("synthetic-secret", json.dumps(dict(entry.options)))
        self.assertNotIn("turn_key_id", entry.options)
        self.assertEqual(self.bridge.webrtc_config, {
            "enabled": True, "key_id": "synthetic-key", "api_token": "synthetic-secret",
            "token_configured": True,
        })
        manager = self.hass.config_entries.options
        result = await self._open(other, "global_settings")
        fields = probatio.to_field_list(
            result["data_schema"], custom_serializer=cv.custom_serializer
        )
        self.assertNotIn("synthetic-secret", json.dumps(fields))
        self.assertEqual(next(field for field in fields if field["name"] == "turn_key_id")
                         ["default"], "synthetic-key")
        token = next(field for field in fields if field["name"] == "turn_api_token")
        self.assertEqual(token["selector"]["text"]["type"], "password")
        self.assertNotIn("default", token)
        manager.async_abort(result["flow_id"])
        # Home Assistant keeps the token in its private store only.
        self.assertEqual(await Store(self.hass, 1, SETTINGS_STORAGE_KEY).async_load(), {
            "turn_enabled": True, "turn_key_id": "synthetic-key",
            "turn_api_token": "synthetic-secret",
        })
        self.assertNotIn("synthetic-secret", json.dumps(
            [state.as_dict() for state in self.hass.states.async_all()], default=str))
        self.hass.data.pop(SETTINGS_STORAGE_KEY)
        self.bridge.restart()
        restored = netvue_local.async_get_settings(self.hass)
        public = await restored.async_public()
        self.assertEqual(public, {
            "turn_enabled": True, "turn_key_id": "synthetic-key",
            "turn_token_configured": True,
        })
        await restored.async_restore()
        await restored.async_restore()  # idempotent
        self.assertEqual(self.bridge.webrtc_config, {
            "enabled": True, "key_id": "synthetic-key", "api_token": "synthetic-secret",
            "token_configured": True,
        })

    async def test_turn_token_preservation_clear_and_failed_update(self):
        entry = await self.create_entry()
        result = await self._init(
            entry, "global_settings", turn_enabled=True, turn_key_id="synthetic-key",
            turn_api_token="synthetic-secret",
        )
        self.assertEqual(result["type"], "create_entry")
        await self.hass.async_block_till_done()
        result = await self._init(
            entry, "global_settings", turn_key_id="second-key", turn_api_token="",
        )
        self.assertEqual(result["type"], "create_entry")
        await self.hass.async_block_till_done()
        self.assertEqual(self.bridge.webrtc_config["api_token"], "synthetic-secret")
        result = await self._init(entry, "global_settings", turn_clear_token=True)
        self.assertEqual(result["errors"], {"base": "invalid_global_settings"})
        self.hass.config_entries.options.async_abort(result["flow_id"])
        self.bridge.status_override = 503
        result = await self._init(entry, "global_settings", turn_key_id="third-key")
        self.assertEqual(result["errors"], {"base": "bridge_unavailable"})
        self.assertEqual((await netvue_local.async_get_settings(self.hass).async_public())
                         ["turn_key_id"], "second-key")
        self.hass.config_entries.options.async_abort(result["flow_id"])
        self.bridge.status_override = None
        with patch.object(netvue_local, "async_set_webrtc_config",
                          side_effect=[BridgeError("synthetic failure"), None]) as put:
            result = await self._init(entry, "global_settings", turn_key_id="new-key")
        self.assertEqual(result["errors"], {"base": "bridge_unavailable"})
        # The failed update is rolled back to the previous key.
        self.assertEqual([call.kwargs["key_id"] for call in put.call_args_list],
                         ["new-key", "second-key"])
        self.hass.config_entries.options.async_abort(result["flow_id"])
        result = await self._init(
            entry, "global_settings", turn_enabled=False, turn_clear_token=True,
        )
        self.assertEqual(result["type"], "create_entry")
        await self.hass.async_block_till_done()
        self.assertEqual(self.bridge.webrtc_config["api_token"], "")
        self.assertFalse((await netvue_local.async_get_settings(self.hass).async_public())
                         ["turn_token_configured"])

    async def test_bridge_turn_credentials_stay_authoritative_until_set_from_ha(self):
        self.bridge.webrtc_config = {
            "enabled": True, "key_id": "environment-key",
            "api_token": "environment-secret", "token_configured": True,
        }
        # A store from before 0.4.0 that only managed the retired recording settings.
        await Store(self.hass, 1, SETTINGS_STORAGE_KEY, private=True).async_save({
            "retention_days": 14, "storage_limit_gb": 1, "turn_enabled": False,
            "turn_key_id": "", "_managed_sections": ["recording"],
        })
        entry = await self.create_entry()
        self.assertNotIn(("PUT", "/api/v1/webrtc/config"), self.bridge.requests)
        public = await netvue_local.async_get_settings(self.hass).async_public()
        self.assertEqual(public, {
            "turn_enabled": True, "turn_key_id": "environment-key",
            "turn_token_configured": True,
        })
        # Home Assistant restores TURN once it sets it, so it needs the token itself.
        result = await self._init(entry, "global_settings", turn_key_id="updated-key")
        self.assertEqual(result["errors"], {"base": "invalid_global_settings"})
        self.hass.config_entries.options.async_abort(result["flow_id"])
        self.assertEqual(self.bridge.webrtc_config["key_id"], "environment-key")
        result = await self._init(entry, "global_settings", turn_key_id="updated-key",
                                  turn_api_token="ha-secret")
        self.assertEqual(result["type"], "create_entry")
        self.assertEqual(self.bridge.webrtc_config["api_token"], "ha-secret")
        saved = await Store(self.hass, 1, SETTINGS_STORAGE_KEY).async_load()
        self.assertEqual(saved, {
            "turn_enabled": True, "turn_key_id": "updated-key", "turn_api_token": "ha-secret",
        })
        self.hass.data.pop(SETTINGS_STORAGE_KEY)
        # The restarted bridge is back to its environment configuration.
        self.bridge.webrtc_config = {
            "enabled": True, "key_id": "environment-key",
            "api_token": "environment-secret", "token_configured": True,
        }
        await netvue_local.async_get_settings(self.hass).async_restore()
        self.assertEqual(self.bridge.webrtc_config["key_id"], "updated-key")
        self.assertEqual(self.bridge.webrtc_config["api_token"], "ha-secret")

    async def test_legacy_store_that_managed_turn_is_restored(self):
        self.bridge.webrtc_config = {
            "enabled": True, "key_id": "environment-key",
            "api_token": "environment-secret", "token_configured": True,
        }
        await Store(self.hass, 1, SETTINGS_STORAGE_KEY, private=True).async_save({
            "retention_days": 14, "storage_limit_gb": 1, "turn_enabled": False,
            "turn_key_id": "stored-key", "turn_token_configured": False,
            "_managed_sections": ["recording", "turn"],
        })
        await self.create_entry()
        self.assertEqual(self.bridge.webrtc_config, {
            "enabled": False, "key_id": "stored-key", "api_token": "",
            "token_configured": False,
        })

    async def test_legacy_store_without_token_asks_to_enter_it_again(self):
        # Stores before 0.4.0 kept TURN but not its token (the bridge persisted it).
        await Store(self.hass, 1, SETTINGS_STORAGE_KEY, private=True).async_save({
            "turn_enabled": True, "turn_key_id": "stored-key", "turn_token_configured": True,
        })
        with self.assertLogs("custom_components.netvue_local", "WARNING") as logs:
            entry = await self.create_entry()
            await self.create_entry(host=OTHER_HOST)
        self.assertEqual(len(logs.output), 1)
        self.assertIn("enter it again", logs.output[0])
        # Enabled TURN without a token would be refused: nothing is sent.
        self.assertNotIn(("PUT", "/api/v1/webrtc/config"), self.bridge.requests)
        self.assertEqual(await netvue_local.async_get_settings(self.hass).async_public(), {
            "turn_enabled": True, "turn_key_id": "stored-key", "turn_token_configured": False,
        })
        result = await self._init(entry, "global_settings", turn_key_id="stored-key")
        self.assertEqual(result["errors"], {"base": "invalid_global_settings"})
        self.hass.config_entries.options.async_abort(result["flow_id"])
        result = await self._init(entry, "global_settings", turn_api_token="synthetic-secret")
        self.assertEqual(result["type"], "create_entry")
        self.assertEqual(self.bridge.webrtc_config, {
            "enabled": True, "key_id": "stored-key", "api_token": "synthetic-secret",
            "token_configured": True,
        })

    async def test_bridge_restart_readds_camera_and_restores_turn_settings(self):
        entry = await self.create_entry()
        await self.create_entry(host=OTHER_HOST)
        result = await self._init(
            entry, "global_settings", turn_enabled=True, turn_key_id="synthetic-key",
            turn_api_token="synthetic-secret",
        )
        self.assertEqual(result["type"], "create_entry")
        await self.hass.async_block_till_done()
        self.bridge.restart()
        self.bridge.requests.clear()
        with self.assertNoLogs("custom_components.netvue_local"):
            await self.refresh(entry)
        self.assertIn(HOST, self.bridge.cameras)
        self.assertEqual(self.bridge.webrtc_config, {
            "enabled": True, "key_id": "synthetic-key", "api_token": "synthetic-secret",
            "token_configured": True,
        })
        self.assertEqual(self.bridge.requests.count(("PUT", "/api/v1/webrtc/config")), 1)
        # An existing camera means the bridge kept its settings: nothing is sent again.
        await self.refresh(entry)
        self.assertEqual(self.bridge.requests.count(("PUT", "/api/v1/webrtc/config")), 1)

        # A failed restore is logged without the token and never fails reconciliation.
        self.bridge.restart()
        with patch.object(netvue_local, "async_set_webrtc_config",
                          side_effect=BridgeError("Bridge returned HTTP 400")), \
                self.assertLogs(level="DEBUG") as logs:
            await self.refresh(entry)
        self.assertIn("Unable to restore the TURN settings", "\n".join(logs.output))
        self.assertNotIn("synthetic-secret", "\n".join(logs.output))
        self.assertIn(HOST, self.bridge.cameras)
        self.assertTrue(entry.runtime_data.last_update_success)
        self.assertIsNone(entry.runtime_data.data.manager_error)

    async def test_options_form_serializes_for_frontend(self):
        entry = await self.create_entry()
        manager = self.hass.config_entries.options
        menu = await manager.async_init(entry.entry_id)
        self.assertEqual(menu["menu_options"], ["camera", "global_settings"])
        manager.async_abort(menu["flow_id"])
        for step in ("camera", "global_settings"):
            with self.subTest(step=step):
                result = await self._open(entry, step)
                fields = probatio.to_field_list(
                    result["data_schema"], custom_serializer=cv.custom_serializer
                )
                json.dumps(fields)
                manager.async_abort(result["flow_id"])

    async def _open(self, entry, step):
        manager = self.hass.config_entries.options
        result = await manager.async_init(entry.entry_id)
        self.assertEqual(result["type"], "menu")
        self.assertIn(step, result["menu_options"])
        result = await manager.async_configure(result["flow_id"], {"next_step_id": step})
        self.assertEqual(result["step_id"], step)
        return result

    async def _init(self, entry, step, **values):
        result = await self._open(entry, step)
        return await self.hass.config_entries.options.async_configure(result["flow_id"], values)

    async def test_host_change_moves_session_and_reloads_entry(self):
        entry = await self.create_entry()
        camera_entity = self.entity_id(entry, "camera")
        result = await self._init(entry, "camera", host=OTHER_HOST)
        self.assertEqual(result["type"], "create_entry")
        await self.hass.async_block_till_done()
        self.assertEqual(entry.state, ConfigEntryState.LOADED)
        self.assertEqual(list(self.bridge.cameras), [OTHER_HOST])
        self.assertEqual(self.bridge.cameras[OTHER_HOST]["stream_name"], "netvue_192_168_10_3")
        self.assertEqual(self.entity_id(entry, "camera"), camera_entity)

    async def test_legacy_ai_options_are_dropped_and_host_change_works(self):
        entry = await self.create_entry()
        ai_options = {
            "ai_enabled": True,
            "ai_confidence": 0.6,
            "ai_fps": 3,
            "ai_confirmation_frames": 3,
            "ai_zones": {"garden": [0.1, 0.2, 0.8, 0.9]},
        }
        self.hass.config_entries.async_update_entry(entry, options=ai_options)
        result = await self._init(entry, "camera", host=OTHER_HOST)
        self.assertEqual(result["type"], "create_entry")
        await self.hass.async_block_till_done()
        self.assertFalse(set(ai_options) & set(entry.options))
        self.assertEqual(entry.state, ConfigEntryState.LOADED)
        self.assertEqual(list(self.bridge.cameras), [OTHER_HOST])

    async def test_retired_entities_and_event_history_are_removed(self):
        entry = await self.create_entry()
        registry = er.async_get(self.hass)
        current = {e.entity_id for e in er.async_entries_for_config_entry(registry, entry.entry_id)}
        retired = [("binary_sensor", "ai_detection"), ("binary_sensor", "zone_entrance"),
                   ("sensor", "detected_objects"), ("sensor", "recording"),
                   ("button", "start_recording"), ("button", "stop_recording"),
                   ("switch", "ai_detection_enabled"), ("switch", "continuous_recording")]
        for domain, suffix in retired:
            registry.async_get_or_create(domain, DOMAIN, f"{entry.entry_id}_{suffix}",
                                         config_entry=entry)
        events = Store(self.hass, 1, f"{DOMAIN}_events_{entry.entry_id}")
        await events.async_save({"events": []})

        await self.hass.config_entries.async_reload(entry.entry_id)
        await self.hass.async_block_till_done()

        self.assertEqual(entry.state, ConfigEntryState.LOADED)
        kept = {e.entity_id for e in er.async_entries_for_config_entry(registry, entry.entry_id)}
        self.assertEqual(kept, current)
        self.assertIsNone(await events.async_load())

    async def test_host_change_retries_after_bridge_recovers(self):
        entry = await self.create_entry()
        stop_camera = netvue_local.async_stop_camera

        async def stop_bridge_after_unload(hass, host):
            await stop_camera(hass, host)
            await self.bridge.stop()

        with patch.object(netvue_local, "async_stop_camera",
                          side_effect=stop_bridge_after_unload):
            result = await self._init(entry, "camera", host=OTHER_HOST)
            self.assertEqual(result["type"], "create_entry")
            await self.hass.async_block_till_done()

            self.assertEqual(entry.options["host"], OTHER_HOST)
            self.assertEqual(entry.state, ConfigEntryState.SETUP_RETRY)
            self.assertIn(("DELETE", f"/api/v1/cameras/{HOST}"), self.bridge.requests)
            self.assertNotIn(HOST, self.bridge.cameras)
            self.assertNotIn(OTHER_HOST, self.bridge.cameras)

            await self.bridge.start()
            await self.hass.config_entries.async_reload(entry.entry_id)
            await self.hass.async_block_till_done()

        self.assertEqual(entry.state, ConfigEntryState.LOADED)
        self.assertNotIn(HOST, self.bridge.cameras)
        self.assertIn(OTHER_HOST, self.bridge.cameras)
        self.assertIn(("POST", "/api/v1/cameras"), self.bridge.requests)

    async def test_option_validation(self):
        entry = await self.create_entry()
        other = await self.create_entry(host=OTHER_HOST, name="Other")
        self.assertEqual(other.state, ConfigEntryState.LOADED)
        cases = {
            "invalid_input": {"host": "8.8.8.8"},
            "already_configured": {"host": OTHER_HOST},
        }
        for error, values in cases.items():
            with self.subTest(error):
                result = await self._init(entry, "camera", **values)
                self.assertEqual(result["errors"], {"base": error})
                self.hass.config_entries.options.async_abort(result["flow_id"])
        self.assertEqual(set(self.bridge.cameras), {HOST, OTHER_HOST})

    async def test_host_change_is_refused_while_bridge_unavailable(self):
        entry = await self.create_entry()
        self.bridge.status_override = 503
        result = await self._init(entry, "camera", host=OTHER_HOST)
        self.assertEqual(result["errors"], {"base": "bridge_unavailable"})
        self.assertEqual(entry.options, {})
        self.assertIn(HOST, self.bridge.cameras)


class EntityTests(HassTestCase):
    async def test_entities_device_and_initial_states(self):
        entry = await self.create_entry(name="Salon")
        registry = er.async_get(self.hass)
        entities = er.async_entries_for_config_entry(registry, entry.entry_id)
        self.assertEqual(
            sorted((e.domain, e.unique_id.removeprefix(entry.entry_id)) for e in entities),
            [("binary_sensor", "_rtsp"), ("binary_sensor", "_unavailable"),
             ("button", "_restart"), ("camera", ""),
             ("sensor", "_bitrate"), ("sensor", "_diagnostic"), ("sensor", "_frame_rate"),
             ("sensor", "_resolution"), ("sensor", "_session")],
        )
        device = dr.async_entries_for_config_entry(dr.async_get(self.hass), entry.entry_id)
        self.assertEqual([(d.name, d.manufacturer) for d in device], [("Salon", "Netvue")])
        self.assertEqual(self.state(entry, "binary_sensor", "rtsp").state, "on")
        self.assertEqual(self.state(entry, "binary_sensor", "unavailable").state, "off")
        self.assertEqual(self.state(entry, "sensor", "session").state, "supervising")
        self.assertEqual(self.state(entry, "sensor", "diagnostic").state, "healthy")
        # Restart is only offered for a stopped or failed session.
        self.assertEqual(self.state(entry, "button", "restart").state, "unavailable")
        entity = camera.get_camera_from_entity_id(self.hass, self.entity_id(entry, "camera"))
        self.assertEqual(await entity.stream_source(), f"rtsp://127.0.0.1:8554/{STREAM_NAME}")
        self.assertEqual(entity.stream_options["rtsp_transport"], "tcp")

    async def test_camera_image_and_badge(self):
        entry = await self.create_entry()
        entity_id = self.entity_id(entry, "camera")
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
        entry = await self.create_entry()
        entity_id = self.entity_id(entry, "camera")
        with patch("custom_components.netvue_local.camera.async_get_stream_image",
                   new=AsyncMock(return_value=None)):
            with self.assertRaises(HomeAssistantError):
                await camera.async_get_image(self.hass, entity_id)
        self.rtsp_available = False
        await self.refresh(entry)
        with self.assertRaises(HomeAssistantError):
            await camera.async_get_image(self.hass, entity_id)

    async def test_rtsp_loss_marks_camera_unavailable_and_recovers(self):
        entry = await self.create_entry()
        self.rtsp_available = False
        await self.refresh(entry)
        self.assertEqual(self.state(entry, "camera").state, "unavailable")
        self.assertEqual(self.state(entry, "binary_sensor", "rtsp").state, "off")
        self.assertEqual(self.state(entry, "binary_sensor", "unavailable").state, "on")
        self.assertEqual(self.state(entry, "sensor", "diagnostic").state, "stream_unavailable")
        self.rtsp_available = True
        await self.refresh(entry)
        self.assertNotEqual(self.state(entry, "camera").state, "unavailable")
        self.assertEqual(self.state(entry, "sensor", "diagnostic").state, "healthy")

    async def test_bridge_outage_does_not_hide_a_live_rtsp_stream(self):
        entry = await self.create_entry()
        await self.bridge.stop()
        await self.refresh(entry)
        self.assertEqual(entry.state, ConfigEntryState.LOADED)
        self.assertEqual(self.state(entry, "sensor", "session").state, "unavailable")
        self.assertEqual(self.state(entry, "button", "restart").state, "unavailable")
        self.assertEqual(self.state(entry, "sensor", "diagnostic").state, "bridge_unavailable")
        self.assertEqual(self.state(entry, "binary_sensor", "rtsp").state, "on")
        self.assertNotEqual(self.state(entry, "camera").state, "unavailable")
        await self.bridge.start()
        await self.refresh(entry)
        self.assertEqual(self.state(entry, "sensor", "session").state, "supervising")
        self.assertEqual(self.state(entry, "sensor", "diagnostic").state, "healthy")

    async def test_failed_session_is_diagnosed_not_restarted_and_button_restarts_it(self):
        entry = await self.create_entry()
        self.bridge.cameras[HOST].update(
            state="failed", error="Camera authentication rejected [authentication]")
        await self.refresh(entry)
        session = self.state(entry, "sensor", "session")
        self.assertEqual(session.state, "failed")
        self.assertEqual(session.attributes["error"],
                         "Camera authentication rejected [authentication]")
        diagnostic = self.state(entry, "sensor", "diagnostic")
        self.assertEqual(diagnostic.state, "authentication_failed")
        self.assertIn("authentication", diagnostic.attributes["details"])
        self.assertNotIn(("POST", f"/api/v1/cameras/{HOST}/start"), self.bridge.requests)
        button = self.entity_id(entry, "button", "restart")
        self.assertNotEqual(self.hass.states.get(button).state, "unavailable")

        self.bridge.status_override = 503
        with self.assertRaisesRegex(HomeAssistantError, "HTTP 503"):
            await self.hass.services.async_call(
                "button", "press", {"entity_id": button}, blocking=True)
        self.bridge.status_override = None
        await self.hass.services.async_call(
            "button", "press", {"entity_id": button}, blocking=True)
        await self.hass.async_block_till_done()
        self.assertEqual(self.state(entry, "sensor", "session").state, "supervising")
        self.assertEqual(self.state(entry, "button", "restart").state, "unavailable")
        self.assertEqual(self.bridge.requests.count(
            ("POST", f"/api/v1/cameras/{HOST}/start")), 2)

    async def test_restart_button_follows_session_state(self):
        entry = await self.create_entry()
        self.assertEqual(self.state(entry, "button", "restart").state, "unavailable")
        self.bridge.cameras[HOST]["state"] = "stopped"
        await self.refresh(entry)
        self.assertEqual(self.state(entry, "sensor", "diagnostic").state, "session_stopped")
        self.assertEqual(self.state(entry, "button", "restart").state, "unknown")


class LifecycleTests(HassTestCase):
    async def test_harness_never_opens_ha_listeners(self):
        await self.create_entry()
        self.assertIsNone(self.hass.http._server)
        self.assertNotIn("zeroconf", self.hass.config.components)

    async def test_setup_retries_when_bridge_is_down_then_loads_on_reload(self):
        await self.bridge.stop()
        entry = await self.create_entry()
        self.assertEqual(entry.state, ConfigEntryState.SETUP_RETRY)
        self.assertEqual(er.async_entries_for_config_entry(
            er.async_get(self.hass), entry.entry_id), [])
        await self.bridge.start()
        await self.hass.config_entries.async_reload(entry.entry_id)
        await self.hass.async_block_till_done()
        self.assertEqual(entry.state, ConfigEntryState.LOADED)
        self.assertEqual(self.state(entry, "sensor", "session").state, "supervising")

    async def test_unsupported_entry_data_is_not_loaded_nor_sent_to_bridge(self):
        entry = await self.add_raw_entry({
            "host": HOST, "stream_name": STREAM_NAME,
            "stream_url": "rtsp://192.168.10.2:8554/x"})
        self.assertEqual(entry.state, ConfigEntryState.SETUP_RETRY)
        self.assertEqual(self.bridge.requests, [])
        self.assertEqual(self.hass.states.async_entity_ids(), [])

    async def test_reload_keeps_one_session_and_same_entities(self):
        entry = await self.create_entry()
        before = self.entity_id(entry, "camera")
        old = entry.runtime_data
        await self.hass.config_entries.async_reload(entry.entry_id)
        await self.hass.async_block_till_done()
        self.assertEqual(entry.state, ConfigEntryState.LOADED)
        self.assertIsNot(entry.runtime_data, old)
        self.assertEqual(self.entity_id(entry, "camera"), before)
        self.assertEqual(list(self.bridge.cameras), [HOST])
        self.assertEqual(len(er.async_entries_for_config_entry(
            er.async_get(self.hass), entry.entry_id)), 9)

    async def test_removal_deletes_session_entities_and_device(self):
        entry = await self.create_entry()
        entry_id = entry.entry_id
        await self.hass.config_entries.async_remove(entry_id)
        await self.hass.async_block_till_done()
        self.assertEqual(self.bridge.cameras, {})
        self.assertEqual(er.async_entries_for_config_entry(
            er.async_get(self.hass), entry_id), [])
        self.assertEqual(dr.async_entries_for_config_entry(
            dr.async_get(self.hass), entry_id), [])
        self.assertEqual(self.hass.states.async_entity_ids("camera"), [])

    async def test_removal_of_one_camera_leaves_the_other_session(self):
        first = await self.create_entry()
        await self.create_entry(host=OTHER_HOST, name="Other")
        await self.hass.config_entries.async_remove(first.entry_id)
        await self.hass.async_block_till_done()
        self.assertEqual(list(self.bridge.cameras), [OTHER_HOST])

    async def test_unload_failure_keeps_session_and_entities(self):
        entry = await self.create_entry()
        self.bridge.status_override = 503
        self.assertFalse(await self.hass.config_entries.async_unload(entry.entry_id))
        await self.hass.async_block_till_done()
        self.assertEqual(entry.state, ConfigEntryState.FAILED_UNLOAD)
        self.assertIn(HOST, self.bridge.cameras)
        for domain in ("camera", "binary_sensor", "sensor", "button"):
            self.assertTrue(self.hass.states.async_entity_ids(domain), domain)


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

    async def _camera(self, entry):
        return camera.get_camera_from_entity_id(self.hass, self.entity_id(entry, "camera"))

    async def test_live_webrtc_is_left_to_ha_provider_with_bridge_turn_servers(self):
        server = {
            "urls": ["turns:turn.cloudflare.com:443?transport=tcp"],
            "username": "temporary-user", "credential": "temporary-password",
        }
        self.bridge.turn_response = {"ice_servers": [server], "expires_in": 1800}
        entry = await self.create_entry()
        entity = await self._camera(entry)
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
        config = entity.async_get_webrtc_client_configuration().to_frontend_dict()
        self.assertIn(server, config["configuration"]["iceServers"])

        go2rtc = _FakeGo2rtc()
        remove = camera.async_register_webrtc_provider(self.hass, go2rtc)
        await self.hass.async_block_till_done()
        self.assertIs(entity.webrtc_provider, go2rtc)
        self.assertEqual(entity.camera_capabilities.frontend_stream_types,
                         {camera.StreamType.HLS, camera.StreamType.WEB_RTC})
        messages = []
        await entity.async_handle_async_webrtc_offer("browser-offer", "live", messages.append)
        self.assertEqual(messages, [camera.WebRTCAnswer("go2rtc-answer")])
        self.assertIn(server, go2rtc.ice_servers)
        # The microphone rides go2rtc's connection: no signalling of our own.
        self.assertIn("camera/webrtc/offer", self.hass.data[websocket_api.DOMAIN])
        self.assertFalse([command for command in self.hass.data.get(websocket_api.DOMAIN, {})
                          if command.startswith("netvue_local/")])
        remove()
        await self.hass.async_block_till_done()

    async def test_turn_refresh_expiry_and_unload_cancellation_follow_entity_lifecycle(self):
        first_server = {
            "urls": ["turns:first.example:443?transport=tcp"],
            "username": "first-user",
            "credential": "first-password",
        }
        refreshed_server = {
            "urls": ["turns:refreshed.example:443?transport=tcp"],
            "username": "refreshed-user",
            "credential": "refreshed-password",
        }
        self.bridge.turn_response = {"ice_servers": [first_server], "expires_in": 60}
        now = [100.0]
        sleeper = _ControlledSleeper()
        refresh_results = asyncio.Queue()
        get_credentials = camera_platform.async_get_turn_credentials

        async def observe_refresh(hass):
            result = await get_credentials(hass)
            refresh_results.put_nowait(result)
            return result

        with (
            patch.object(camera_platform, "asyncio", SimpleNamespace(
                sleep=sleeper.sleep, gather=asyncio.gather,
            )),
            patch.object(camera_platform, "async_get_turn_credentials", observe_refresh),
            patch("custom_components.netvue_local.turn.monotonic",
                  side_effect=lambda: now[0]),
        ):
            entry = await self.create_entry()
            async with asyncio.timeout(3):
                await refresh_results.get()
                self.assertEqual(await sleeper.calls.get(), 60)

            entity = camera.get_camera_from_entity_id(
                self.hass, self.entity_id(entry, "camera"),
            )
            config = entity.async_get_webrtc_client_configuration().to_frontend_dict()
            self.assertIn(first_server, config["configuration"]["iceServers"])

            now[0] = 160.0
            expired = entity.async_get_webrtc_client_configuration().to_frontend_dict()
            self.assertNotIn(first_server, expired["configuration"]["iceServers"])

            self.bridge.turn_response = {
                "ice_servers": [refreshed_server],
                "expires_in": 1800,
            }
            sleeper.releases.put_nowait(None)
            async with asyncio.timeout(3):
                await refresh_results.get()
                self.assertEqual(await sleeper.calls.get(), 60)

            refreshed = entity.async_get_webrtc_client_configuration().to_frontend_dict()
            self.assertIn(refreshed_server, refreshed["configuration"]["iceServers"])

            camera_entity_id = self.entity_id(entry, "camera")
            async with asyncio.timeout(3):
                await self.hass.config_entries.async_remove(entry.entry_id)
            await self.hass.async_block_till_done()
            self.assertIsNone(self.hass.states.get(camera_entity_id))

    async def test_turn_enabled_after_the_entity_loads_reaches_it(self):
        server = {"urls": ["turns:later.example:443?transport=tcp"],
                  "username": "later-user", "credential": "later-password"}
        self.bridge.turn_response = None
        sleeper = _ControlledSleeper()
        with patch.object(camera_platform, "asyncio", SimpleNamespace(
            sleep=sleeper.sleep, gather=asyncio.gather,
        )):
            entry = await self.create_entry()
            async with asyncio.timeout(3):
                self.assertEqual(await sleeper.calls.get(), 60)
            entity = camera.get_camera_from_entity_id(self.hass, self.entity_id(entry, "camera"))
            self.assertNotIn(server, entity.async_get_webrtc_client_configuration()
                             .to_frontend_dict()["configuration"].get("iceServers", []))

            # TURN is enabled from the global settings: no reload of the entry.
            self.bridge.turn_response = {"ice_servers": [server], "expires_in": 1800}
            sleeper.releases.put_nowait(None)
            async with asyncio.timeout(3):
                self.assertEqual(await sleeper.calls.get(), 60)
            config = entity.async_get_webrtc_client_configuration().to_frontend_dict()
            self.assertIn(server, config["configuration"]["iceServers"])
            async with asyncio.timeout(3):
                await self.hass.config_entries.async_remove(entry.entry_id)

    async def test_retired_player_options_are_dropped_silently(self):
        entry = await self.add_raw_entry(
            {"host": HOST, "stream_name": "netvue_192_168_10_2",
             "stream_url": "rtsp://127.0.0.1:8554/netvue_192_168_10_2"},
            options={"webrtc_enabled": False, "experimental_talkback": True,
                     "host": HOST, "stream_name": "netvue_192_168_10_2",
                     "stream_url": "rtsp://127.0.0.1:8554/netvue_192_168_10_2"},
        )
        self.assertEqual(entry.state, ConfigEntryState.LOADED)
        self.assertEqual(set(entry.options), {"host", "stream_name", "stream_url"})
        self.assertEqual(self.providers(), set())


class FrontendTests(HassTestCase):
    async def test_card_is_served_once_for_all_entries(self):
        self.hass.config.components.add("frontend")
        with patch("homeassistant.components.frontend.add_extra_js_url") as add_js, patch(
            "homeassistant.components.http.HomeAssistantHTTP.async_register_static_paths",
            new_callable=AsyncMock,
        ) as register, patch(
            "homeassistant.components.panel_custom.async_register_panel",
            new_callable=AsyncMock,
        ) as register_panel:
            await self.create_entry()
            await self.create_entry(host=OTHER_HOST, name="Other")
            await self.hass.async_block_till_done()
        register.assert_awaited_once()
        (config,) = register.await_args.args[0]
        self.assertRegex(config.url_path, r"^/netvue_local/frontend/\d+\.\d+\.\d+$")
        for module in (
            "netvue-camera-card.js",
            "netvue-camera-wall-card.js",
            "netvue-camera-status-card.js",
            "card-editors.js",
            "netvue-settings-panel.js",
        ):
            self.assertTrue((Path(config.path) / module).is_file())
        register_panel.assert_awaited_once()
        panel = register_panel.await_args.kwargs
        self.assertEqual(panel["frontend_url_path"], "netvue-settings")
        self.assertEqual(panel["webcomponent_name"], "netvue-settings-panel")
        self.assertEqual(panel["module_url"], f"{config.url_path}/netvue-settings-panel.js")
        self.assertTrue(panel["require_admin"])
        self.assertEqual(panel["config_panel_domain"], DOMAIN)
        self.assertNotIn("sidebar_title", panel)
        self.assertEqual(
            [call.args[1] for call in add_js.call_args_list],
            [f"{config.url_path}/netvue-camera-card.js"],
        )

    async def test_card_module_is_registered_when_frontend_loads_later(self):
        with patch("homeassistant.components.frontend.add_extra_js_url") as add_js, patch(
            "homeassistant.components.http.HomeAssistantHTTP.async_register_static_paths",
            new_callable=AsyncMock,
        ), patch(
            "homeassistant.components.panel_custom.async_register_panel",
            new_callable=AsyncMock,
        ) as register_panel:
            await self.create_entry()
            add_js.assert_not_called()
            register_panel.assert_not_called()

            self.hass.config.components.add("frontend")
            self.hass.bus.async_fire(
                EVENT_COMPONENT_LOADED, {"component": "frontend"}
            )
            await self.hass.async_block_till_done()

        register_panel.assert_awaited_once()
        add_js.assert_called_once()
        self.assertRegex(add_js.call_args.args[1],
                         r"^/netvue_local/frontend/\d+\.\d+\.\d+/netvue-camera-card\.js$")

    async def test_headless_install_skips_the_extra_module(self):
        with patch("homeassistant.components.frontend.add_extra_js_url") as add_js:
            await self.create_entry()
        add_js.assert_not_called()
