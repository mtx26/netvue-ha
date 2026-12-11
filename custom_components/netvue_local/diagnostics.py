"""Downloadable diagnostics, without TURN secrets, addresses or serial numbers."""

from dataclasses import asdict
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import CONF_HOST, CONF_TURN_API_TOKEN, CONF_TURN_KEY_ID

TO_REDACT = {CONF_HOST, CONF_TURN_KEY_ID, CONF_TURN_API_TOKEN, "serial_number", "wifi_ssid"}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[str, Any]:
    # No runtime data while setup waits for the bridge: configuration only.
    coordinator = getattr(entry, "runtime_data", None)
    data = (coordinator and coordinator.data) or {}
    cameras = {}
    for subentry_id, subentry in entry.subentries.items():
        camera = {"title": subentry.title, "host": subentry.data[CONF_HOST]}
        if (state := data.get(subentry_id)) is not None:
            session = state.session
            camera |= {
                "rtsp_available": state.rtsp_available,
                "bridge_error": state.manager_error,
                "session": session and {
                    "state": session.state,
                    "error": session.error,
                    "connection_port": session.connection_port,
                    "health": session.health and session.health._asdict(),
                    "metadata": session.metadata and asdict(session.metadata),
                },
            }
        cameras[subentry_id] = camera
    turn = coordinator.turn if coordinator else None
    return async_redact_data({
        "loaded": coordinator is not None,
        "bridge_version": coordinator.bridge_version if coordinator else None,
        "turn": {
            "configured": bool(entry.data.get(CONF_TURN_API_TOKEN)),
            "servers_offered": len(turn.usable()) if turn else 0,
        },
        "cameras": cameras,
    }, TO_REDACT)
