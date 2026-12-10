"""Camera backed by the bridge's RTSP stream.

Home Assistant's go2rtc serves live WebRTC from ``stream_source`` and relays the
browser microphone to the bridge's RTSP backchannel; the entity only adds the
bridge TURN servers.
"""

from io import BytesIO
from math import hypot

from PIL import Image
from homeassistant.components.camera import (
    Camera, CameraEntityCapabilities, CameraEntityFeature, WebRTCClientConfiguration,
    async_get_stream_image,
)
from homeassistant.components.stream import CONF_RTSP_TRANSPORT
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import NetvueCoordinator, NetvueEntity
from .rtsp import stream_url_for_host

PARALLEL_UPDATES = 0
_BADGE_SIZE = 80


def _badge_image(image: bytes) -> bytes:
    with Image.open(BytesIO(image)) as source:
        # Leave room for JPEG edge artifacts and circular HA badges.
        scale = (_BADGE_SIZE - 6) / hypot(source.width, source.height)
        size = (max(1, round(source.width * scale)),
                max(1, round(source.height * scale)))
        resized = source.convert("RGB").resize(size, Image.Resampling.LANCZOS)
        badge = Image.new("RGB", (_BADGE_SIZE, _BADGE_SIZE), "black")
        badge.paste(resized, ((_BADGE_SIZE - size[0]) // 2, (_BADGE_SIZE - size[1]) // 2))
        output = BytesIO()
        badge.save(output, format="JPEG")
        return output.getvalue()


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    coordinator = entry.runtime_data
    for subentry_id in coordinator.cameras:
        async_add_entities([NetvueCamera(coordinator, subentry_id)],
                           config_subentry_id=subentry_id)


class NetvueCamera(NetvueEntity, Camera):
    # Frigate's camera of the same device name then keeps camera.<name>, without _2.
    _attr_name = "Netvue"
    _attr_supported_features = CameraEntityFeature.STREAM
    # The bridge stream offers an RTSP backchannel that HA's go2rtc relays.
    _attr_camera_entity_capabilities = CameraEntityCapabilities(two_way_audio=True)

    def __init__(self, coordinator: NetvueCoordinator, subentry_id: str) -> None:
        Camera.__init__(self)
        NetvueEntity.__init__(self, coordinator, subentry_id)
        self.stream_options[CONF_RTSP_TRANSPORT] = "tcp"

    @callback
    def _async_get_webrtc_client_configuration(self) -> WebRTCClientConfiguration:
        # HA hands these servers to the browser and to go2rtc for each offer.
        configuration = WebRTCClientConfiguration()
        if (turn := self.coordinator.turn) is not None:
            configuration.configuration.ice_servers.extend(turn.usable())
        return configuration

    @property
    def available(self) -> bool:
        return super().available and self.data is not None and self.data.rtsp_available

    async def async_camera_image(
        self, width: int | None = None, height: int | None = None
    ) -> bytes | None:
        # HA Stream caches its last image and otherwise stretches it to the request size.
        image = await async_get_stream_image(
            self, wait_for_next_keyframe=width is None and height is None
        )
        if image is not None and width == height == _BADGE_SIZE:
            return await self.hass.async_add_executor_job(_badge_image, image)
        return image

    async def stream_source(self) -> str:
        return stream_url_for_host(self.host)
