"""TURN servers of the bridge, offered to Home Assistant's WebRTC clients.

Live video, camera audio and the browser microphone all go through Home
Assistant's go2rtc and the camera's RTSP ``stream_source``; the bridge only
provides temporary Cloudflare TURN credentials through ``GET /api/v1/webrtc/ice``.
"""

from dataclasses import dataclass
from time import monotonic

from mashumaro import MissingField
from homeassistant.core import HomeAssistant
from webrtc_models import RTCIceServer

from .bridge_api import BridgeError, async_request


@dataclass(frozen=True)
class TurnCredentials:
    servers: tuple[RTCIceServer, ...]
    expires: float

    def usable(self) -> tuple[RTCIceServer, ...]:
        return self.servers if monotonic() < self.expires else ()


UNAVAILABLE = TurnCredentials((), 0)


async def async_get_turn_credentials(hass: HomeAssistant) -> TurnCredentials | None:
    """None if TURN is off, UNAVAILABLE if Cloudflare gave no credentials."""
    status, data = await async_request(hass, "GET", "webrtc/ice", ok=(200, 204, 404, 503))
    if status in (204, 404):
        return None
    if status == 503:
        return UNAVAILABLE
    # Never put the response or its temporary credentials in an error message.
    servers = data.get("ice_servers") if isinstance(data, dict) else None
    expires_in = data.get("expires_in") if isinstance(data, dict) else None
    if (not isinstance(servers, list) or not servers
            or type(expires_in) is not int or not 0 < expires_in <= 3600):
        raise BridgeError("Bridge returned an invalid ICE response")
    for server in servers:
        if (not isinstance(server, dict) or not isinstance(server.get("urls"), list)
                or not server["urls"] or not all(isinstance(url, str) for url in server["urls"])
                or not isinstance(server.get("username"), str) or not server["username"]
                or not isinstance(server.get("credential"), str) or not server["credential"]):
            raise BridgeError("Bridge returned an invalid ICE server")
    try:
        parsed = tuple(RTCIceServer.from_dict(server) for server in servers)
    except MissingField as exc:
        raise BridgeError("Bridge returned an invalid ICE server") from exc
    return TurnCredentials(parsed, monotonic() + expires_in)
