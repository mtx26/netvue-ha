"""Offline tests for the pinned Home Assistant integration environment."""

import asyncio
import json
import unittest
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image, ImageDraw

from custom_components.netvue_local.bridge_api import (
    BridgeError, CameraHealth, SessionStatus, async_discover_cameras,
)
from custom_components.netvue_local.binary_sensor import NetvueCameraUnavailableSensor
from custom_components.netvue_local import button as button_platform
from custom_components.netvue_local.button import NetvueRestartButton
from custom_components.netvue_local.camera import NetvueCamera
from custom_components.netvue_local.coordinator import CameraData, CameraSettings
from custom_components.netvue_local.rtsp import (
    async_probe_stream, stream_name_for_host, stream_url_from_name, validate_host,
    validate_stream_url,
)
from custom_components.netvue_local.sensor import (
    NetvueBitrateSensor, NetvueDiagnosticSensor, NetvueFrameRateSensor, NetvueResolutionSensor,
    NetvueSessionSensor, _DIAGNOSTIC_OPTIONS, _diagnostic_state,
)
from homeassistant.exceptions import HomeAssistantError
from homeassistant.components.camera import (
    CameraEntityFeature, CameraImageView, StreamType, WebRTCAnswer, WebRTCCandidate, WebRTCError,
)
from homeassistant.components.camera.webrtc import DATA_WEBRTC_PROVIDERS
from webrtc_models import RTCIceCandidateInit


class ConfigurationTests(unittest.TestCase):
    def test_urls_and_addresses(self):
        self.assertEqual(validate_host("192.168.10.2"), "192.168.10.2")
        self.assertEqual(validate_stream_url("rtsp://127.0.0.1:8554/netvue2"),
                         "rtsp://127.0.0.1:8554/netvue2")
        for url in ["rtsp://192.168.10.2:8554/x", "rtsp://user:pw@127.0.0.1:8554/x",
                    "rtsp://127.0.0.1:8554/x?secret=x", "http://127.0.0.1:8554/x",
                    "rtsp://127.0.0.1/x", "rtsp://127.0.0.1:8555/x",
                    "rtsp://127.0.0.1:8554/a/b", "rtsp://127.0.0.1:8554/x%0d"]:
            with self.assertRaises(ValueError):
                validate_stream_url(url)
        with self.assertRaises(ValueError):
            validate_host("8.8.8.8")

    def test_stream_names(self):
        self.assertEqual(stream_name_for_host("192.168.10.2"), "netvue_192_168_10_2")
        self.assertEqual(stream_url_from_name("netvue2"), "rtsp://127.0.0.1:8554/netvue2")
        self.assertEqual(stream_url_from_name("camera_2-test"), "rtsp://127.0.0.1:8554/camera_2-test")
        for name in ("", "a/b", "../a", "foo?x", "foo#bar", "foo bar", "foo%20", "é", "x\n"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                stream_url_from_name(name)

    def test_translations_have_matching_keys(self):
        base = Path(__file__).parents[1] / "custom_components" / "netvue_local"
        def keys(value):
            return {key: keys(item) for key, item in value.items()} if isinstance(value, dict) else None
        reference = keys(json.loads((base / "strings.json").read_text(encoding="utf-8")))
        for lang in ("fr", "en"):
            translated = json.loads((base / "translations" / f"{lang}.json")
                                    .read_text(encoding="utf-8"))
            self.assertEqual(keys(translated), reference)
            states = translated["entity"]["sensor"]["diagnostic"]["state"]
            self.assertEqual(set(states), set(_DIAGNOSTIC_OPTIONS))


class RTSPTests(unittest.IsolatedAsyncioTestCase):
    @staticmethod
    def fake_connection(response):
        reader = asyncio.StreamReader()
        reader.feed_data(response)
        reader.feed_eof()
        writer = SimpleNamespace(write=unittest.mock.Mock(),
                                 drain=unittest.mock.AsyncMock(),
                                 close=unittest.mock.Mock(),
                                 wait_closed=unittest.mock.AsyncMock())
        return reader, writer

    async def test_h264_and_absent_stream(self):
        body = b"v=0\r\nm=video 0 RTP/AVP 96\r\na=rtpmap:96 H264/90000\r\n"

        available = (b"RTSP/1.0 200 OK\r\nContent-Type: application/sdp\r\nContent-Length: "
                     + str(len(body)).encode() + b"\r\n\r\n" + body)
        absent = b"RTSP/1.0 404 Not Found\r\nContent-Length: 0\r\n\r\n"
        successful_connection = self.fake_connection(available)
        missing_connection = self.fake_connection(absent)
        with patch("custom_components.netvue_local.rtsp.asyncio.open_connection",
                   new=unittest.mock.AsyncMock(side_effect=[
                       successful_connection, missing_connection,
                   ])) as connect:
            url = "rtsp://127.0.0.1:8554/netvue2"
            self.assertTrue(await async_probe_stream(url))
            self.assertFalse(await async_probe_stream(url))
        self.assertEqual(connect.await_args_list[0].args, ("127.0.0.1", 8554))
        self.assertNotIn(b"Authorization:", successful_connection[1].write.call_args.args[0])
        missing_connection[1].close.assert_called_once()
        missing_connection[1].wait_closed.assert_awaited_once()

    async def test_malformed_missing_or_oversized_headers_are_rejected(self):
        valid_body = b"v=0\r\na=rtpmap:96 H264/90000\r\n"
        responses = {
            "malformed content length": (
                b"RTSP/1.0 200 OK\r\nContent-Type: application/sdp\r\n"
                b"Content-Length: invalid\r\n\r\n"
            ),
            "missing content length": (
                b"RTSP/1.0 200 OK\r\nContent-Type: application/sdp\r\n\r\n"
                + valid_body
            ),
            "oversized content length": (
                b"RTSP/1.0 200 OK\r\nContent-Type: application/sdp\r\n"
                b"Content-Length: 16385\r\n\r\n"
            ),
            "malformed content type header": (
                b"RTSP/1.0 200 OK\r\nContent-Type application/sdp\r\n"
                + f"Content-Length: {len(valid_body)}\r\n\r\n".encode()
                + valid_body
            ),
            "oversized header block": (
                b"RTSP/1.0 200 OK\r\nX-Fill: " + b"x" * 16384
                + b"\r\n\r\n"
            ),
        }

        for case, response in responses.items():
            with self.subTest(case=case):
                connection = self.fake_connection(response)
                with patch("custom_components.netvue_local.rtsp.asyncio.open_connection",
                           new=unittest.mock.AsyncMock(return_value=connection)):
                    self.assertFalse(await async_probe_stream(
                        "rtsp://127.0.0.1:8554/netvue2"
                    ))

    async def test_truncated_sdp_is_rejected(self):
        response = (
            b"RTSP/1.0 200 OK\r\nContent-Type: application/sdp\r\n"
            b"Content-Length: 100\r\n\r\nv=0\r\na=rtpmap:96 H264/90000\r\n"
        )
        connection = self.fake_connection(response)
        with patch("custom_components.netvue_local.rtsp.asyncio.open_connection",
                   new=unittest.mock.AsyncMock(return_value=connection)):
            self.assertFalse(await async_probe_stream("rtsp://127.0.0.1:8554/netvue2"))

    async def test_valid_non_h264_sdp_is_rejected(self):
        body = b"v=0\r\nm=video 0 RTP/AVP 96\r\na=rtpmap:96 VP8/90000\r\n"
        response = (
            b"RTSP/1.0 200 OK\r\nContent-Type: application/sdp\r\n"
            + f"Content-Length: {len(body)}\r\n\r\n".encode()
            + body
        )
        connection = self.fake_connection(response)
        with patch("custom_components.netvue_local.rtsp.asyncio.open_connection",
                   new=unittest.mock.AsyncMock(return_value=connection)):
            self.assertFalse(await async_probe_stream("rtsp://127.0.0.1:8554/netvue2"))

    async def test_connection_timeout_returns_false(self):
        original_timeout = asyncio.timeout

        async def never_connect(*args, **kwargs):
            await asyncio.Event().wait()

        with (
            patch("custom_components.netvue_local.rtsp.asyncio.open_connection",
                  new=unittest.mock.AsyncMock(side_effect=never_connect)),
            patch("custom_components.netvue_local.rtsp.asyncio.timeout",
                  return_value=original_timeout(0)),
        ):
            self.assertFalse(await async_probe_stream("rtsp://127.0.0.1:8554/netvue2"))

    async def test_connection_is_closed_when_probe_returns_early(self):
        response = b"RTSP/1.0 404 Not Found\r\nContent-Length: 0\r\n\r\n"
        connection = self.fake_connection(response)
        with patch("custom_components.netvue_local.rtsp.asyncio.open_connection",
                   new=unittest.mock.AsyncMock(return_value=connection)):
            self.assertFalse(await async_probe_stream("rtsp://127.0.0.1:8554/netvue2"))
        connection[1].close.assert_called_once()
        connection[1].wait_closed.assert_awaited_once()


def _coordinator(data: CameraData | None = None, **attributes) -> SimpleNamespace:
    """One camera "cam" at 192.168.10.2, its data as the bridge coordinator holds it."""
    return SimpleNamespace(
        cameras={"cam": CameraSettings("Test", "192.168.10.2", "hd", "netvue_192_168_10_2")},
        data={"cam": data} if data else {},
        last_update_success=True, turn=None, device_info=lambda _id: None, **attributes)


STREAM_URL = "rtsp://127.0.0.1:8554/netvue_192_168_10_2"
# Diagnostic of an A=11 answer to the LIVE request (internal/netvue).
LIVE_REFUSED = "Camera reported an error [LIVE response]"
SESSION_LIMIT = "camera session limit reached (SESSIONS_LIMIT_EXCESS)"


class HomeAssistantApiTests(unittest.IsolatedAsyncioTestCase):
    async def test_discovery_api_contract_and_validation(self):
        hass = SimpleNamespace()
        response = unittest.mock.MagicMock()
        response.status = 200
        response.json = unittest.mock.AsyncMock(return_value={
            "cameras": [{"host": "192.168.10.2", "metadata": {"serial_number": "SN-1"}},
                        {"host": "10.0.0.2"}, {"host": "192.168.10.2"}],
        })
        context = unittest.mock.MagicMock()
        context.__aenter__ = unittest.mock.AsyncMock(return_value=response)
        context.__aexit__ = unittest.mock.AsyncMock(return_value=False)
        response.content_type = "application/json"
        session = SimpleNamespace(request=unittest.mock.Mock(return_value=context))
        with patch("custom_components.netvue_local.bridge_api.async_get_clientsession",
                   return_value=session):
            self.assertEqual(await async_discover_cameras(hass),
                             {"192.168.10.2": "SN-1", "10.0.0.2": None})
            session.request.assert_called_once_with(
                "POST", "http://127.0.0.1:8765/api/v1/discovery")
            response.json.return_value = {"cameras": []}
            self.assertEqual(await async_discover_cameras(hass), {})
            for payload in ({}, {"cameras": None}, {"cameras": [{}]},
                            {"cameras": [{"host": "8.8.8.8"}]},
                            {"cameras": [{"host": 42}]}):
                response.json.return_value = payload
                with self.subTest(payload=payload), self.assertRaises(BridgeError):
                    await async_discover_cameras(hass)
            response.status = 503
            with self.assertRaisesRegex(BridgeError, "HTTP 503"):
                await async_discover_cameras(hass)
            response.status = 200
            response.json.side_effect = ValueError("invalid JSON")
            with self.assertRaises(BridgeError):
                await async_discover_cameras(hass)
            context.__aenter__.side_effect = TimeoutError()
            with self.assertRaises(BridgeError):
                await async_discover_cameras(hass)

    async def test_camera_badge_preserves_entire_image_and_other_snapshots(self):
        camera = NetvueCamera(
            _coordinator(CameraData(SessionStatus("supervising", None), True)), "cam")
        camera.hass = SimpleNamespace(async_add_executor_job=asyncio.to_thread)
        self.assertFalse(camera.use_stream_for_stills)

        for size in ((160, 90), (90, 160), (120, 120)):
            with self.subTest(size=size):
                source = Image.new("RGB", size, "white")
                draw = ImageDraw.Draw(source)
                for x, y, color in ((0, 0, "red"), (size[0] - 20, 0, "green"),
                                    (0, size[1] - 20, "blue"),
                                    (size[0] - 20, size[1] - 20, "yellow")):
                    draw.rectangle((x, y, x + 19, y + 19), fill=color)
                buf = BytesIO()
                source.save(buf, format="JPEG", quality=100)
                original = buf.getvalue()
                with patch("custom_components.netvue_local.camera.async_get_stream_image",
                           new=unittest.mock.AsyncMock(return_value=original)) as get_image:
                    badge = await camera.async_camera_image(width=80, height=80)
                    self.assertEqual(await camera.async_camera_image(width=640, height=360),
                                     original)
                    self.assertEqual(await camera.async_camera_image(), original)
                self.assertEqual(get_image.await_args_list, [
                    unittest.mock.call(camera, wait_for_next_keyframe=False),
                    unittest.mock.call(camera, wait_for_next_keyframe=False),
                    unittest.mock.call(camera, wait_for_next_keyframe=True),
                ])
                with Image.open(BytesIO(badge)) as image:
                    self.assertEqual(image.size, (80, 80))
                    pixels = image.convert("RGB")
                    box = pixels.point(lambda value: 255 if value > 45 else 0).getbbox()
                    self.assertIsNotNone(box)
                    x0, y0, x1, y1 = box
                    self.assertAlmostEqual((x1 - x0) / (y1 - y0), size[0] / size[1],
                                           delta=0.08)
                    for x, y in ((x0, y0), (x1, y0), (x0, y1), (x1, y1)):
                        self.assertLessEqual((x - 40) ** 2 + (y - 40) ** 2, 40 ** 2)
                    for x, y, channel in ((x0 + 4, y0 + 4, 0), (x1 - 5, y0 + 4, 1),
                                          (x0 + 4, y1 - 5, 2)):
                        self.assertGreater(pixels.getpixel((x, y))[channel], 100)
                    yellow = pixels.getpixel((x1 - 5, y1 - 5))
                    self.assertGreater(min(yellow[:2]), 100)

    async def test_camera_proxy_badge_does_not_change_snapshot(self):
        camera = NetvueCamera(_coordinator(), "cam")
        camera.hass = SimpleNamespace(async_add_executor_job=asyncio.to_thread)
        buf = BytesIO()
        Image.new("RGB", (320, 180), "white").save(buf, format="JPEG")
        original = buf.getvalue()
        stream = SimpleNamespace(async_get_image=unittest.mock.AsyncMock(return_value=original))
        camera.stream = stream
        view = CameraImageView(None)
        badge = await view.handle(SimpleNamespace(query={"width": "80", "height": "80"}),
                                  camera)
        scaled = await view.handle(SimpleNamespace(query={"width": "100", "height": "50"}),
                                   camera)
        snapshot = await view.handle(SimpleNamespace(query={}), camera)
        self.assertEqual(badge.content_type, "image/jpeg")
        with Image.open(BytesIO(badge.body)) as image:
            self.assertEqual(image.size, (80, 80))
        with Image.open(BytesIO(scaled.body)) as image:
            self.assertAlmostEqual(image.width / image.height, 320 / 180, delta=0.03)
        self.assertEqual(snapshot.body, original)
        with Image.open(BytesIO(snapshot.body)) as image:
            self.assertEqual(image.size, (320, 180))
        self.assertEqual(stream.async_get_image.await_args_list, [
            unittest.mock.call(width=None, height=None, wait_for_next_keyframe=False),
            unittest.mock.call(width=None, height=None, wait_for_next_keyframe=False),
            unittest.mock.call(width=None, height=None, wait_for_next_keyframe=True),
        ])

    async def test_camera_image_unavailable_is_not_replaced(self):
        camera = NetvueCamera(_coordinator(), "cam")
        with patch("custom_components.netvue_local.camera.async_get_stream_image",
                   new=unittest.mock.AsyncMock(return_value=None)):
            self.assertIsNone(await camera.async_camera_image(width=80, height=80))
        camera.hass = SimpleNamespace(async_add_executor_job=asyncio.to_thread)
        with patch("custom_components.netvue_local.camera.async_get_stream_image",
                   new=unittest.mock.AsyncMock(return_value=b"not an image")):
            with self.assertRaises(OSError):
                await camera.async_camera_image(width=80, height=80)

    async def test_thumbnails_use_the_sub_stream_while_it_runs(self):
        coordinator = _coordinator()
        camera = NetvueCamera(coordinator, "cam")
        camera.hass = SimpleNamespace(async_add_executor_job=asyncio.to_thread)
        buf = BytesIO()
        Image.new("RGB", (640, 360), "white").save(buf, format="JPEG")
        source = buf.getvalue()
        sub_stream = f"-rtsp_transport tcp -i {STREAM_URL}_sd"
        cases = [
            ("connected", "hd", (80, 80), sub_stream),
            ("connected", "hd", (640, 360), sub_stream),
            ("connected", "hd", (1280, 720), sub_stream),
            ("connected", "hd", (None, None), None),
            # Not running, or not there: the main stream.
            ("connecting", "hd", (640, 360), None),
            ("unavailable", "hd", (640, 360), None),
            (None, "hd", (640, 360), None),
            # SD alone: the main stream is the 360p one.
            (None, "sd", (640, 360), None),
        ]
        for state, quality, (width, height), expected in cases:
            with self.subTest(state=state, quality=quality, width=width):
                coordinator.data = {"cam": CameraData(SessionStatus(
                    "supervising", None, sub_stream=state, quality=quality), True)}
                with (
                    patch("custom_components.netvue_local.camera.async_get_ffmpeg_image",
                          new=unittest.mock.AsyncMock(return_value=source)) as get_sub,
                    patch("custom_components.netvue_local.camera.async_get_stream_image",
                          new=unittest.mock.AsyncMock(return_value=source)) as get_main,
                ):
                    self.assertIsNotNone(await camera.async_camera_image(width, height))
                if expected is None:
                    get_sub.assert_not_awaited()
                    get_main.assert_awaited_once()
                else:
                    get_sub.assert_awaited_once_with(camera.hass, expected)
                    get_main.assert_not_awaited()

    async def test_camera_offers_two_way_audio_over_webrtc_only(self):
        camera = NetvueCamera(
            _coordinator(CameraData(SessionStatus("supervising", None), True)), "cam")
        camera.hass = SimpleNamespace()
        provider = SimpleNamespace(
            async_register_camera=unittest.mock.AsyncMock(),
            async_handle_async_webrtc_offer=unittest.mock.AsyncMock(),
            async_on_webrtc_candidate=unittest.mock.AsyncMock(),
            async_close_session=unittest.mock.Mock(),
        )
        self.assertEqual(camera.supported_features, CameraEntityFeature.STREAM)
        self.assertTrue(camera.camera_entity_capabilities.two_way_audio)
        with patch("homeassistant.components.camera.entity.async_is_preview_feature_enabled",
                   return_value=True):
            capabilities = camera.camera_capabilities
            self.assertEqual(capabilities.frontend_stream_types, {StreamType.HLS})
            self.assertFalse(capabilities.two_way_audio)
            with self.assertRaisesRegex(HomeAssistantError, "does not support WebRTC"):
                await camera.async_handle_async_webrtc_offer("offer", "session", lambda _: None)
            with patch.object(camera, "_async_get_supported_webrtc_provider",
                              new=unittest.mock.AsyncMock(return_value=provider)):
                await camera.async_refresh_providers(write_state=False)
            provider.async_register_camera.assert_awaited_once_with(camera)
            capabilities = camera.camera_capabilities
            self.assertEqual(capabilities.frontend_stream_types,
                             {StreamType.HLS, StreamType.WEB_RTC})
            self.assertTrue(capabilities.two_way_audio)
            send_message = unittest.mock.Mock()
            await camera.async_handle_async_webrtc_offer("offer", "session", send_message)
            provider.async_handle_async_webrtc_offer.assert_awaited_once_with(
                camera, "offer", "session", send_message
            )
            await camera.async_on_webrtc_candidate("session", "candidate")
            provider.async_on_webrtc_candidate.assert_awaited_once_with("session", "candidate")
            camera.close_webrtc_session("session")
            provider.async_close_session.assert_called_once_with("session")

    async def test_webrtc_provider_selection_and_signalling_preserve_ha_messages(self):
        camera = NetvueCamera(
            _coordinator(CameraData(SessionStatus("supervising", None), True)), "cam")
        candidate = RTCIceCandidateInit(
            candidate="candidate:1 1 UDP 1 192.0.2.1 1234 typ host",
            sdp_mid="0", sdp_m_line_index=0,
        )
        messages = [
            WebRTCAnswer("answer"), WebRTCCandidate(candidate),
            WebRTCError("failed", "negotiation failed"),
        ]

        async def offer(_camera, _offer, _session, send_message):
            for message in messages:
               send_message(message)

        provider = unittest.mock.Mock()
        provider.async_is_supported.side_effect = lambda source: source == STREAM_URL
        provider.async_register_camera = unittest.mock.AsyncMock()
        provider.async_unregister_camera = unittest.mock.AsyncMock()
        provider.async_handle_async_webrtc_offer = unittest.mock.AsyncMock(side_effect=offer)
        provider.async_on_webrtc_candidate = unittest.mock.AsyncMock()
        camera.hass = SimpleNamespace(data={DATA_WEBRTC_PROVIDERS: {provider}})
        await camera.async_refresh_providers(write_state=False)
        provider.async_is_supported.assert_called_once_with(STREAM_URL)
        self.assertIs(camera.webrtc_provider, provider)

        received = []
        await camera.async_handle_async_webrtc_offer("offer", "session", received.append)
        self.assertEqual(received, messages)
        await camera.async_on_webrtc_candidate("session", candidate)
        provider.async_on_webrtc_candidate.assert_awaited_once_with("session", candidate)
        camera.close_webrtc_session("session")
        provider.async_close_session.assert_called_once_with("session")

        camera.hass.data[DATA_WEBRTC_PROVIDERS].clear()
        await camera.async_refresh_providers(write_state=False)
        provider.async_unregister_camera.assert_awaited_once_with(camera)
        self.assertIsNone(camera.webrtc_provider)
        self.assertEqual(camera.camera_capabilities.frontend_stream_types, {StreamType.HLS})
        with self.assertRaises(HomeAssistantError):
            await camera.async_on_webrtc_candidate("session", candidate)

    async def test_session_diagnostic_and_explicit_restart(self):
        coordinator = _coordinator(
            CameraData(SessionStatus("failed", "Camera authentication rejected"), False),
            async_request_refresh=unittest.mock.AsyncMock(),
        )
        sensor = NetvueSessionSensor(coordinator, "cam", "session")
        button = NetvueRestartButton(coordinator, "cam", "restart")
        button.hass = SimpleNamespace()
        start = unittest.mock.AsyncMock()
        patch.object(button_platform, "async_start_camera", start).start()
        self.addCleanup(patch.stopall)
        self.assertTrue(sensor.available)
        self.assertEqual(sensor.native_value, "failed")
        self.assertEqual(sensor.extra_state_attributes, {"error": "Camera authentication rejected"})
        self.assertTrue(button.available)
        await button.async_press()
        start.assert_awaited_once_with(button.hass, "192.168.10.2", "netvue_192_168_10_2")
        coordinator.async_request_refresh.assert_awaited_once()

        coordinator.data = {"cam": CameraData(SessionStatus("supervising", None), True)}
        self.assertTrue(button.available)
        self.assertEqual(sensor.extra_state_attributes, {})
        # A supervised session is stopped first, to reconnect from scratch.
        stop = unittest.mock.AsyncMock()
        patch.object(button_platform, "async_stop_camera", stop).start()
        calls = unittest.mock.Mock()
        calls.attach_mock(stop, "stop")
        calls.attach_mock(start, "start")
        await button.async_press()
        self.assertEqual([name for name, *_ in calls.mock_calls], ["stop", "start"])
        coordinator.data = {"cam": CameraData(SessionStatus("stopping", None), False)}
        self.assertFalse(button.available)
        coordinator.data = {"cam": CameraData(SessionStatus("stopped", None), False)}
        self.assertTrue(button.available)
        coordinator.data = {"cam": CameraData(None, True)}
        self.assertFalse(sensor.available)
        self.assertFalse(button.available)
        self.assertIsNone(sensor.native_value)
        self.assertEqual(sensor.extra_state_attributes, {})

        start.side_effect = BridgeError("Bridge returned HTTP 503")
        # Checked on the error itself: its text needs a running Home Assistant.
        with self.assertRaises(HomeAssistantError) as raised:
            await button.async_press()
        self.assertEqual((raised.exception.translation_key,
                          raised.exception.translation_placeholders),
                         ("restart_failed", {"error": "Bridge returned HTTP 503"}))

    async def test_unavailable_alert_and_actionable_diagnostic(self):
        coordinator = _coordinator(CameraData(SessionStatus("supervising", None), True))
        unavailable = NetvueCameraUnavailableSensor(coordinator, "cam", "unavailable")
        diagnostic = NetvueDiagnosticSensor(coordinator, "cam", "diagnostic")
        self.assertFalse(unavailable.is_on)
        self.assertEqual(diagnostic.native_value, "healthy")

        coordinator.data = {"cam": CameraData(SessionStatus("supervising", None), False)}
        self.assertTrue(unavailable.is_on)
        self.assertEqual(diagnostic.native_value, "stream_unavailable")

        frame_rate = NetvueFrameRateSensor(coordinator, "cam", "frame_rate")
        bitrate = NetvueBitrateSensor(coordinator, "cam", "bitrate")
        resolution = NetvueResolutionSensor(coordinator, "cam", "resolution")
        for sensor in (frame_rate, bitrate, resolution):
            self.assertFalse(sensor.available)  # no health from the bridge yet

        health = CameraHealth("reconnecting", "2026-01-01T00:00:00Z", 2, 12.5, "Connection error", 0.8)
        coordinator.data = {"cam": CameraData(SessionStatus("supervising", None, health=health), False)}
        self.assertEqual(diagnostic.native_value, "reconnecting")
        self.assertEqual(diagnostic.extra_state_attributes["reconnection_count"], 2)
        for changing in ("last_frame_at", "downtime_seconds", "frame_rate"):
            self.assertNotIn(changing, diagnostic.extra_state_attributes)
        self.assertEqual(frame_rate.native_value, 0.8)
        self.assertFalse(bitrate.available)  # older bridge: no bitrate
        self.assertFalse(resolution.available)  # no SPS yet

        health = CameraHealth("connected", "2026-01-01T00:00:00Z", 0, 0, None, 14.94, 950.46,
                              1920, 1080)
        coordinator.data = {"cam": CameraData(SessionStatus("supervising", None, health=health), True)}
        self.assertEqual(frame_rate.native_value, 14.94)
        self.assertTrue(bitrate.available)
        self.assertEqual(bitrate.native_value, 950.46)
        self.assertTrue(resolution.available)
        self.assertEqual(resolution.native_value, "1920×1080")

        def refused(state, last_error):
            health = CameraHealth(state, None, 1, 0.0, last_error)
            return CameraData(SessionStatus("supervising", None, health=health), False)

        cases = [
            (CameraData(None, False, "Cannot reach the local bridge manager"),
             "bridge_unavailable"),
            (CameraData(SessionStatus("failed", "Camera authentication rejected [authentication]"),
                        False), "authentication_failed"),
            (CameraData(SessionStatus("failed", "Connection error [camera connection]"),
                        False), "connection_failed"),
            (CameraData(SessionStatus("failed", "Video publication failed [RTSP publication]"),
                        False), "publication_failed"),
            (CameraData(SessionStatus("failed", "Invalid Netvue protocol data [LIVE response]"),
                        False), "protocol_error"),
            (CameraData(SessionStatus("failed", "Video stream not ready or interrupted [LIVE packet]"),
                        False), "video_interrupted"),
            (CameraData(SessionStatus("failed", "Unexpected camera session error"), False),
             "session_failed"),
            # A=11, from a bridge that stopped on it.
            (CameraData(SessionStatus("failed", f"{LIVE_REFUSED}: {SESSION_LIMIT}"), False),
             "camera_refused"),
            # A=11 retried like a disconnection.
            (refused("reconnecting", f"{LIVE_REFUSED}: unrecognized camera error code"),
             "camera_refused"),
            (refused("unavailable", f"{LIVE_REFUSED}: {SESSION_LIMIT}"), "camera_refused"),
            (refused("reconnecting", "Connection error [camera connection]"), "reconnecting"),
            # The last error stays after a recovery.
            (refused("recovered", f"{LIVE_REFUSED}: {SESSION_LIMIT}"), "recovered"),
            (CameraData(SessionStatus("stopped", None), False), "session_stopped"),
            (CameraData(None, False), "session_unknown"),
        ]
        for data, expected in cases:
            with self.subTest(expected=expected):
                coordinator.data = {"cam": data}
                self.assertEqual(_diagnostic_state(data), expected)
                self.assertEqual(diagnostic.native_value, expected)
        coordinator.data = {"cam": CameraData(
            SessionStatus("failed", "Camera authentication rejected [authentication]"), False
        )}
        self.assertEqual(
            diagnostic.extra_state_attributes,
            {"details": "Camera authentication rejected [authentication]"},
        )
        coordinator.data = {"cam": CameraData(None, False, "Cannot reach the local bridge manager")}
        self.assertEqual(
            diagnostic.extra_state_attributes,
            {"details": "Cannot reach the local bridge manager"},
        )
