"""One-shot merge of the per-camera entries of versions before 0.6, stream names
stored from 0.18, and removal of retired entities.

Each old entry becomes a camera subentry of a single bridge entry, under the
old entry id: unique ids, devices, entity ids and history are kept. The first
enabled old entry becomes the bridge entry; disabled cameras are merged as
active ones. TURN comes from the old settings store; a TURN key the bridge got
from its environment cannot be read back, so a repair issue asks for it.
Remove the merge once no installation runs a version before 0.6.
"""

import logging
from types import MappingProxyType

from homeassistant.config_entries import ConfigEntry, ConfigSubentry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import (
    device_registry as dr, entity_registry as er, issue_registry as ir,
)
from homeassistant.helpers.storage import Store

from .bridge_api import BridgeError, async_request
from .const import (
    BRIDGE_TITLE, CONF_HOST, CONF_STREAM_NAME, CONF_TURN_API_TOKEN, CONF_TURN_KEY_ID, DOMAIN,
    SUBENTRY_CAMERA,
)
from .frigate import CONF_FRIGATE_OFFERED
from .rtsp import stream_name_for_host, validate_host

_LOGGER = logging.getLogger(__name__)

ISSUE_TURN_NOT_MIGRATED = "turn_not_migrated"
_SETTINGS_STORE = f"{DOMAIN}.settings"
# Entity unique id suffixes of 0.5, camera included; others are retired features.
_ENTITY_SUFFIXES = ("", "_rtsp", "_unavailable", "_session", "_diagnostic",
                    "_frame_rate", "_bitrate", "_resolution", "_restart")
# Entity unique id suffixes retired since 0.6, removed when the entry is set up:
# "RTSP H.264 stream available", the inverse of "Camera unavailable".
_RETIRED_SUFFIXES = ("_rtsp",)


async def async_merge_camera_entries(hass: HomeAssistant) -> None:
    old = [entry for entry in hass.config_entries.async_entries(DOMAIN) if entry.version == 1]
    if not old:
        return
    bridge = next((entry for entry in old if not entry.disabled_by), old[0])
    old.remove(bridge)
    old.insert(0, bridge)
    store = Store(hass, 1, _SETTINGS_STORE)
    saved = await store.async_load() or {}
    turn = {CONF_TURN_KEY_ID: "", CONF_TURN_API_TOKEN: ""}
    if saved.get("turn_enabled") and saved.get(CONF_TURN_KEY_ID) and saved.get(CONF_TURN_API_TOKEN):
        turn = {key: saved[key] for key in turn}
    elif await _async_bridge_turn_enabled(hass, saved.get("turn_enabled", False)):
        _LOGGER.warning("The TURN key could not be migrated; enter it in the Netvue Bridge entry")
        # Persistent: nothing creates it again after a Home Assistant restart.
        ir.async_create_issue(
            hass, DOMAIN, ISSUE_TURN_NOT_MIGRATED, config_entry_id=bridge.entry_id,
            is_fixable=False, is_persistent=True, severity=ir.IssueSeverity.WARNING,
            translation_key=ISSUE_TURN_NOT_MIGRATED)
    cameras = {}
    for entry in old:
        try:
            host = validate_host(entry.options.get(CONF_HOST, entry.data.get(CONF_HOST)))
        except (ValueError, TypeError):
            continue
        # An invalid or duplicate address: the camera is dropped with its entities.
        if host not in {camera.unique_id for camera in cameras.values()}:
            cameras[entry.entry_id] = ConfigSubentry(
                data=MappingProxyType({
                    CONF_HOST: host,
                    CONF_FRIGATE_OFFERED: bool(entry.data.get(CONF_FRIGATE_OFFERED)),
                }),
                subentry_id=entry.entry_id, subentry_type=SUBENTRY_CAMERA,
                title=entry.title, unique_id=host,
            )
    hass.config_entries.async_update_entry(
        bridge, version=2, title=BRIDGE_TITLE, data=turn, options={}, unique_id=None)

    devices, entities = dr.async_get(hass), er.async_get(hass)
    for entry in old:
        keep = entry.entry_id in cameras
        if keep and entry.disabled_by and not bridge.disabled_by:
            _LOGGER.warning("Disabled camera %s is now enabled; delete it if unused", entry.title)
        if keep:
            hass.config_entries.async_add_subentry(bridge, cameras[entry.entry_id])
        for device in dr.async_entries_for_config_entry(devices, entry.entry_id):
            if keep:
                devices.async_update_device(
                    device.id, new_config_entry_id=bridge.entry_id,
                    new_config_subentry_id=entry.entry_id,
                    disabled_by=_enabled(bridge, device.disabled_by, dr.DeviceEntryDisabler))
            else:
                devices.async_remove_device(device.id)
        for item in er.async_entries_for_config_entry(entities, entry.entry_id):
            if keep and item.unique_id.removeprefix(entry.entry_id) in _ENTITY_SUFFIXES:
                entities.async_update_entity(
                    item.entity_id, config_entry_id=bridge.entry_id,
                    config_subentry_id=entry.entry_id,
                    disabled_by=_enabled(bridge, item.disabled_by, er.RegistryEntryDisabler))
            else:
                entities.async_remove(item.entity_id)
        # AI event history of 0.4.
        await Store(hass, 1, f"{DOMAIN}_events_{entry.entry_id}").async_remove()
    for entry in old[1:]:
        await hass.config_entries.async_remove(entry.entry_id)
    await store.async_remove()


@callback
def async_store_stream_names(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Minor version 2: each camera keeps the stream Frigate reads when its address
    changes, named after the address Frigate read ("frigate_host", then dropped).
    While Frigate had not followed an address change, the coordinator restarts
    the bridge session under that name, unless it is named after another
    camera's address: that camera keeps it, and this one takes its own."""
    cameras = list(entry.subentries.values())
    taken = {stream_name_for_host(camera.data[CONF_HOST]) for camera in cameras}
    for camera in cameras:
        name = stream_name_for_host(camera.data[CONF_HOST])
        if (frigate_host := camera.data.get("frigate_host")) is not None:
            read = stream_name_for_host(frigate_host)
            if read not in taken:
                name = read
                taken.add(read)
        data = {key: value for key, value in camera.data.items() if key != "frigate_host"}
        hass.config_entries.async_update_subentry(
            entry, camera, data={**data, CONF_STREAM_NAME: name})
    hass.config_entries.async_update_entry(entry, minor_version=2)


@callback
def async_remove_retired_entities(hass: HomeAssistant, entry: ConfigEntry) -> None:
    entities = er.async_get(hass)
    for item in er.async_entries_for_config_entry(entities, entry.entry_id):
        if item.unique_id.removeprefix(item.config_subentry_id or "") in _RETIRED_SUFFIXES:
            entities.async_remove(item.entity_id)


def _enabled(bridge: ConfigEntry, disabled_by, disabler):
    # Disabled with its old entry: enabled with an enabled bridge entry.
    if bridge.disabled_by or disabled_by != disabler.CONFIG_ENTRY:
        return disabled_by
    return None


async def _async_bridge_turn_enabled(hass: HomeAssistant, default: bool) -> bool:
    try:
        _, config = await async_request(hass, "GET", "webrtc/config")
    except BridgeError:
        return default
    return bool(isinstance(config, dict) and config.get("enabled"))
