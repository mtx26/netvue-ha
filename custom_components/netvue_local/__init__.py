"""Netvue Local integration for an existing local bridge."""

import asyncio
import logging
from pathlib import Path

from homeassistant.components.http import StaticPathConfig
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.core import HomeAssistant
from homeassistant.helpers.typing import ConfigType
from homeassistant.loader import async_get_integration
from homeassistant.setup import async_when_setup
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.storage import Store

from .bridge_api import (
    BridgeError,
    async_get_webrtc_config,
    async_set_webrtc_config,
    async_stop_camera,
)
from .const import (
    CONF_HOST,
    CONF_STREAM_NAME,
    CONF_STREAM_URL,
    DOMAIN,
    SETTINGS_PANEL_PATH,
    CONF_TURN_ENABLED,
    CONF_TURN_KEY_ID,
    CONF_TURN_API_TOKEN,
    CONF_TURN_CLEAR_TOKEN,
    GLOBAL_SETTINGS_DEFAULTS,
    SETTINGS_STORAGE_KEY,
)
from .coordinator import NetvueCoordinator
from .rtsp import stream_url_from_name

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [
    Platform.CAMERA,
    Platform.BINARY_SENSOR,
    Platform.SENSOR,
    Platform.BUTTON,
]

FRONTEND_URL = "/netvue_local/frontend"
CARD_MODULE = "netvue-camera-card.js"
SETTINGS_PANEL_MODULE = "netvue-settings-panel.js"
_FRONTEND_DIR = Path(__file__).parent / "frontend"
_STATIC_PATH_KEY = f"{DOMAIN}_frontend_static_path_registered"
_FRONTEND_MODULE_REQUESTED_KEY = f"{DOMAIN}_frontend_module_requested"
_FRONTEND_MODULE_REGISTERED_KEY = f"{DOMAIN}_frontend_module_registered"
_MANAGED_SECTIONS = "_managed_sections"
_TOKEN_CONFIGURED = "turn_token_configured"


class NetvueSettings:
    """TURN settings, token included, kept by Home Assistant for the bridge.

    The bridge holds them in memory only: they are pushed again at startup and
    whenever the bridge has restarted (see NetvueCoordinator).
    """

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self.store = Store(
            hass, 1, SETTINGS_STORAGE_KEY, private=True, atomic_writes=True
        )
        self.lock = asyncio.Lock()
        self.values = dict(GLOBAL_SETTINGS_DEFAULTS)
        self.token_configured = False
        self.loaded = False
        self.managed = False

    async def _load(self) -> None:
        if self.loaded:
            return
        saved = await self.store.async_load()
        # Stores written before 0.4.0 list the sections set from Home Assistant;
        # one that never set TURN leaves the bridge configuration authoritative.
        if saved is not None and "turn" in saved.get(_MANAGED_SECTIONS, ("turn",)):
            self.values.update({key: saved[key] for key in GLOBAL_SETTINGS_DEFAULTS
                                if key in saved})
            self.token_configured = bool(self.values[CONF_TURN_API_TOKEN].strip())
            self.managed = True
            if self.values[CONF_TURN_ENABLED] and not self.token_configured:
                # Older stores did not keep the token; the bridge kept it.
                _LOGGER.warning(
                    "TURN is enabled but its API token is not stored in Home Assistant; "
                    "enter it again in the Netvue global settings"
                )
        else:
            turn = await async_get_webrtc_config(self.hass)
            if (type(turn.get("enabled")) is not bool
                    or not isinstance(turn.get("key_id"), str)
                    or type(turn.get("token_configured")) is not bool):
                raise BridgeError("Bridge returned invalid settings")
            self.values.update({
                CONF_TURN_ENABLED: turn["enabled"],
                CONF_TURN_KEY_ID: turn["key_id"],
                CONF_TURN_API_TOKEN: None,
            })
            self.token_configured = turn["token_configured"]
        self.loaded = True

    async def async_public(self) -> dict:
        async with self.lock:
            await self._load()
            return {
                key: value for key, value in self.values.items()
                if key != CONF_TURN_API_TOKEN
            } | {_TOKEN_CONFIGURED: self.token_configured}

    async def _apply(self, values: dict) -> None:
        await async_set_webrtc_config(
            self.hass,
            enabled=values[CONF_TURN_ENABLED],
            key_id=values[CONF_TURN_KEY_ID],
            api_token=values[CONF_TURN_API_TOKEN],
        )

    async def async_restore(self) -> None:
        async with self.lock:
            await self._load()
            # Enabled TURN without its token would be refused by the bridge.
            if self.managed and (self.token_configured or not self.values[CONF_TURN_ENABLED]):
                await self._apply(self.values)

    async def async_update(self, changes: dict) -> None:
        async with self.lock:
            await self._load()
            values = {**self.values, **{
                key: value for key, value in changes.items()
                if key in GLOBAL_SETTINGS_DEFAULTS
                and (key != CONF_TURN_API_TOKEN or value)
            }}
            # Once set from Home Assistant, TURN is restored from here only: a
            # token known to the bridge alone (environment) is not carried over.
            if changes.get(CONF_TURN_CLEAR_TOKEN) or values[CONF_TURN_API_TOKEN] is None:
                values[CONF_TURN_API_TOKEN] = ""
            if (
                type(values[CONF_TURN_ENABLED]) is not bool
                or not isinstance(values[CONF_TURN_KEY_ID], str)
                or not isinstance(values[CONF_TURN_API_TOKEN], str)
                or len(values[CONF_TURN_KEY_ID]) > 256
                or len(values[CONF_TURN_API_TOKEN]) > 4096
                or (values[CONF_TURN_ENABLED] and (
                    not values[CONF_TURN_KEY_ID].strip()
                    or not values[CONF_TURN_API_TOKEN].strip()
                ))
            ):
                raise ValueError("Invalid global settings")
            if not changes or values == self.values:
                return
            try:
                await self._apply(values)
            except BridgeError:
                try:
                    await self._apply(self.values)
                except BridgeError:
                    pass
                raise
            await self.store.async_save(values)
            self.values = values
            self.token_configured = bool(values[CONF_TURN_API_TOKEN].strip())
            self.managed = True


def async_get_settings(hass: HomeAssistant) -> NetvueSettings:
    if SETTINGS_STORAGE_KEY not in hass.data:
        hass.data[SETTINGS_STORAGE_KEY] = NetvueSettings(hass)
    return hass.data[SETTINGS_STORAGE_KEY]


async def _async_register_frontend(hass: HomeAssistant, _component: str) -> None:
    if hass.data.get(_FRONTEND_MODULE_REGISTERED_KEY):
        return

    from homeassistant.components import frontend, panel_custom

    version = (await async_get_integration(hass, DOMAIN)).version
    frontend.add_extra_js_url(hass, f"{FRONTEND_URL}/{version}/{CARD_MODULE}")
    # Hidden admin page opened by the camera card settings button (no sidebar entry).
    await panel_custom.async_register_panel(
        hass,
        frontend_url_path=SETTINGS_PANEL_PATH,
        webcomponent_name="netvue-settings-panel",
        module_url=f"{FRONTEND_URL}/{version}/{SETTINGS_PANEL_MODULE}",
        require_admin=True,
        config_panel_domain=DOMAIN,
    )
    hass.data[_FRONTEND_MODULE_REGISTERED_KEY] = True


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Serve the Netvue Lovelace card once per Home Assistant instance."""
    if not hass.data.get(_STATIC_PATH_KEY):
        version = (await async_get_integration(hass, DOMAIN)).version
        await hass.http.async_register_static_paths(
            [StaticPathConfig(
                f"{FRONTEND_URL}/{version}",
                str(_FRONTEND_DIR),
                cache_headers=False,
            )]
        )
        hass.data[_STATIC_PATH_KEY] = True

    if "frontend" in hass.config.components:
        await _async_register_frontend(hass, "frontend")
    elif not hass.data.get(_FRONTEND_MODULE_REQUESTED_KEY):
        hass.data[_FRONTEND_MODULE_REQUESTED_KEY] = True
        # Frontend is optional; wait for it if it loads after this integration.
        async_when_setup(hass, "frontend", _async_register_frontend)
    return True


def _managed_camera(entry: ConfigEntry) -> tuple[str, str]:
    host = entry.options.get(CONF_HOST, entry.data.get(CONF_HOST))
    url = entry.options.get(CONF_STREAM_URL, entry.data.get(CONF_STREAM_URL))
    name = entry.options.get(CONF_STREAM_NAME, entry.data.get(CONF_STREAM_NAME))
    if not isinstance(host, str) or not isinstance(name, str):
        raise ValueError("Camera entry must contain the current managed stream settings")
    if url != stream_url_from_name(name):
        raise ValueError("Camera entry contains an unmanaged RTSP URL")
    return host, name


# Options of retired features: WebRTC player switches and the custom AI (now Frigate).
_LEGACY_OPTIONS = (
    "webrtc_enabled", "experimental_talkback",
    "ai_enabled", "ai_confidence", "ai_fps", "ai_confirmation_frames", "ai_zones", "ai_rules",
    "notification_targets", "notification_cooldown",
    "overlay_live", "overlay_replay", "overlay_export",
)
# Unique id suffixes of the entities of those features, AI zones included.
_LEGACY_ENTITIES = (
    "_ai_detection", "_ai_detection_enabled", "_detected_objects", "_recording",
    "_start_recording", "_stop_recording", "_continuous_recording",
)


async def _async_remove_legacy(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Drop the options, entities and AI event history of retired features."""
    if any(key in entry.options for key in _LEGACY_OPTIONS):
        hass.config_entries.async_update_entry(entry, options={
            key: value for key, value in entry.options.items() if key not in _LEGACY_OPTIONS
        })
    registry = er.async_get(hass)
    for item in er.async_entries_for_config_entry(registry, entry.entry_id):
        suffix = item.unique_id.removeprefix(entry.entry_id)
        if suffix in _LEGACY_ENTITIES or suffix.startswith("_zone_"):
            registry.async_remove(item.entity_id)
    await Store(hass, 1, f"{DOMAIN}_events_{entry.entry_id}").async_remove()


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    try:
        camera = _managed_camera(entry)
    except (KeyError, ValueError) as exc:
        raise ConfigEntryNotReady(
            "Camera entry uses an unsupported configuration; remove and add it again"
        ) from exc
    await _async_remove_legacy(hass, entry)
    coordinator = NetvueCoordinator(hass, entry, *camera)
    try:
        await async_get_settings(hass).async_restore()
        await coordinator.camera.async_reconcile()
    except BridgeError as exc:
        raise ConfigEntryNotReady("Netvue Bridge session manager is unavailable") from exc
    await coordinator.async_refresh()
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    camera = _managed_camera(entry)
    unloaded = []
    cancelled = False

    async def finish(operation):
        nonlocal cancelled
        task = asyncio.ensure_future(operation)
        while True:
            try:
                return await asyncio.shield(task)
            except asyncio.CancelledError:
                if task.cancelled():
                    raise
                cancelled = True

    try:
        for platform in PLATFORMS:
            result = await finish(hass.config_entries.async_forward_entry_unload(entry, platform))
            if result:
                unloaded.append(platform)
            if cancelled:
                raise asyncio.CancelledError
            if not result:
                _LOGGER.warning("Unable to unload all Netvue platforms; the bridge session was retained")
                break
        else:
            await finish(async_stop_camera(hass, camera[0]))
            # Once deletion is confirmed, complete the unload rather than
            # restoring an active entry whose bridge session no longer exists.
            return True
    except BaseException as exc:
        if unloaded:
            await finish(hass.config_entries.async_forward_entry_setups(entry, unloaded))
        if cancelled:
            raise asyncio.CancelledError from exc
        if not isinstance(exc, BridgeError):
            raise
        _LOGGER.warning("Unable to stop the bridge session while unloading the entry: %s", exc)
        return False
    if unloaded:
        await finish(hass.config_entries.async_forward_entry_setups(entry, unloaded))
    if cancelled:
        raise asyncio.CancelledError
    return False
