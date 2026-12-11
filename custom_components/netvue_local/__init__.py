"""Netvue Local: Home Assistant side of the local Netvue Bridge.

One config entry stands for the bridge (with the optional Cloudflare TURN key);
each camera is one of its config subentries.
"""

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv, issue_registry as ir
from homeassistant.helpers.typing import ConfigType

from .alerts import async_setup_alerts, setup_offline_alerts
from .bridge_api import BridgeError, async_delete_camera
from .const import CONF_HOST, CONF_TURN_API_TOKEN, DOMAIN
from .coordinator import NetvueCoordinator, async_apply_turn, entry_settings
from .frigate import async_add_to_frigate, async_listen_renames
from .migration import (
    ISSUE_TURN_NOT_MIGRATED, async_merge_camera_entries, async_remove_retired_entities,
    async_store_stream_names,
)

_LOGGER = logging.getLogger(__name__)

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)
PLATFORMS = [Platform.CAMERA, Platform.BINARY_SENSOR, Platform.SENSOR, Platform.BUTTON]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    await async_merge_camera_entries(hass)
    return True


async def async_migrate_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    # Entries of version 1 are merged by async_setup first; a newer version is unknown.
    if entry.version != 2:
        return False
    if entry.minor_version < 2:
        async_store_stream_names(hass, entry)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    try:
        await async_apply_turn(hass, entry)
    except BridgeError as exc:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN, translation_key="bridge_unavailable",
            translation_placeholders={"error": str(exc)},
        ) from exc
    if entry.data.get(CONF_TURN_API_TOKEN):
        ir.async_delete_issue(hass, DOMAIN, ISSUE_TURN_NOT_MIGRATED)
    async_remove_retired_entities(hass, entry)
    coordinator = entry.runtime_data = NetvueCoordinator(hass, entry)
    # Registered first: a camera added during setup still reloads the entry.
    entry.async_on_unload(entry.add_update_listener(_async_entry_updated))
    await coordinator.async_config_entry_first_refresh()
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_create_background_task(hass, async_setup_alerts(hass, entry), f"{DOMAIN}_alerts")
    setup_offline_alerts(hass, entry)
    entry.async_on_unload(async_listen_renames(hass, entry))
    cameras = [entry.subentries[subentry_id] for subentry_id in coordinator.cameras]
    entry.async_create_task(hass, async_add_to_frigate(hass, entry, cameras), f"{DOMAIN}_frigate")
    return True


async def _async_entry_updated(hass: HomeAssistant, entry: ConfigEntry) -> None:
    # Adding, changing or removing a camera, or changing TURN, reloads the entry;
    # the coordinator then adds or stops the bridge sessions.
    if entry_settings(entry) != entry.runtime_data.settings:
        hass.config_entries.async_schedule_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    # Bridge sessions keep running (Frigate reads them); removal stops them.
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    for subentry in entry.subentries.values():
        try:
            await async_delete_camera(hass, subentry.data[CONF_HOST])
        except BridgeError as exc:
            _LOGGER.warning("Unable to stop the bridge session of %s: %s", subentry.title, exc)
