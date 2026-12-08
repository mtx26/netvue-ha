"""Synthetic TURN tests for the camera entity; no media or camera is started."""

import unittest
from types import SimpleNamespace
from unittest.mock import patch

from aiohttp import ClientSession, web
from homeassistant.components.web_rtc import DATA_ICE_SERVERS

from custom_components.netvue_local import camera as camera_platform
from custom_components.netvue_local.const import CONF_HOST, CONF_STREAM_URL


class TurnTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.requests = []
        self.ice_status = 204
        self.ice_payload = None
        self.client = ClientSession()
        app = web.Application()

        async def ice_handler(request):
            self.requests.append((request.method, request.path))
            if self.ice_status in (204, 404, 503):
                return web.Response(status=self.ice_status)
            return web.json_response(self.ice_payload, status=self.ice_status)

        app.router.add_get("/api/v1/webrtc/ice", ice_handler)
        self.runner = web.AppRunner(app)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        self.api_patch = patch("custom_components.netvue_local.bridge_api.API_URL",
                               f"http://127.0.0.1:{port}/api/v1")
        self.client_patch = patch("custom_components.netvue_local.turn.async_get_clientsession",
                                  return_value=self.client)
        self.api_patch.start()
        self.client_patch.start()

    async def setup_camera_platform(self):
        coordinator = SimpleNamespace(
            data=None,
            last_update_success=True,
            async_add_listener=lambda listener: lambda: None,
        )
        hass = SimpleNamespace(
            config=SimpleNamespace(webrtc=SimpleNamespace(ice_servers=[])),
            data={DATA_ICE_SERVERS: []},
        )
        entry = SimpleNamespace(
            options={},
            runtime_data=coordinator,
            data={CONF_HOST: "192.168.10.2", CONF_STREAM_URL: "rtsp://127.0.0.1:8554/a"},
            entry_id="entry",
            title="Netvue",
        )
        entities = []
        await camera_platform.async_setup_entry(
            hass, entry, entities.extend,
        )
        self.assertEqual(len(entities), 1)
        entities[0].hass = hass
        return entities[0]

    async def asyncTearDown(self):
        await self.client.close()
        await self.runner.cleanup()
        self.client_patch.stop()
        self.api_patch.stop()

    @staticmethod
    def turn_urls(entity):
        config = entity.async_get_webrtc_client_configuration().to_frontend_dict()
        return [
            url for server in config["configuration"]["iceServers"] for url in server["urls"]
            if url.startswith(("turn:", "turns:"))
        ]

    async def test_entity_leaves_webrtc_to_home_assistant(self):
        self.ice_status = 404

        entity = await self.setup_camera_platform()

        # No native WebRTC: HA keeps selecting a provider (go2rtc) from stream_source.
        self.assertIs(type(entity).async_handle_async_webrtc_offer,
                      camera_platform.Camera.async_handle_async_webrtc_offer)
        self.assertFalse(entity._supports_native_async_webrtc)
        self.assertEqual(await entity.stream_source(), "rtsp://127.0.0.1:8554/a")
        self.assertEqual(self.requests, [("GET", "/api/v1/webrtc/ice")])
        self.assertEqual(self.turn_urls(entity), [])

    async def test_turn_503_keeps_the_configuration_without_turn_servers(self):
        self.ice_status = 503

        entity = await self.setup_camera_platform()

        self.assertEqual(self.turn_urls(entity), [])

    async def test_malformed_turn_responses_are_reported_without_credentials(self):
        malformed_payloads = (
            {
                "ice_servers": "temporary-user",
                "credential": "temporary-password",
                "expires_in": 1800,
            },
            {
                "ice_servers": [{
                    "urls": [123],
                    "username": "temporary-user",
                    "credential": "temporary-password",
                }],
                "expires_in": 1800,
            },
            {
                "ice_servers": [{
                    "urls": ["turns:turn.example:443?transport=tcp"],
                    "username": "temporary-user",
                    "credential": {"value": "temporary-password"},
                }],
                "expires_in": 1800,
            },
        )
        self.ice_status = 200
        for payload in malformed_payloads:
            with self.subTest(payload=payload):
                self.ice_payload = payload
                with self.assertLogs("custom_components.netvue_local.camera",
                                     level="WARNING") as captured:
                    entity = await self.setup_camera_platform()
                self.assertEqual(self.turn_urls(entity), [])
                logged = "\n".join(captured.output)
                self.assertIn("Unable to read Netvue TURN configuration", logged)
                self.assertNotIn("temporary-user", logged)
                self.assertNotIn("temporary-password", logged)

    async def test_turn_credentials_are_removed_from_public_configuration_at_expiry(self):
        self.ice_status = 200
        self.ice_payload = {
            "ice_servers": [{
                "urls": ["turns:turn.example:443?transport=tcp"],
                "username": "temporary-user",
                "credential": "temporary-password",
            }],
            "expires_in": 60,
        }
        now = [100.0]
        with patch("custom_components.netvue_local.turn.monotonic",
                   side_effect=lambda: now[0]):
            entity = await self.setup_camera_platform()
            configuration = entity.async_get_webrtc_client_configuration()
            initial_servers = configuration.to_frontend_dict()["configuration"]["iceServers"]
            self.assertIn(self.ice_payload["ice_servers"][0], initial_servers)

            now[0] = 160.0
            expired = entity.async_get_webrtc_client_configuration()

        expired_servers = expired.to_frontend_dict()["configuration"]["iceServers"]
        self.assertNotIn(self.ice_payload["ice_servers"][0], expired_servers)
