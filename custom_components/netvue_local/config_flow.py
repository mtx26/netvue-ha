"""Bridge entry (TURN) and its cameras, added as config subentries."""

from contextlib import suppress
from typing import Any

import voluptuous as vol

from homeassistant.components import mqtt
from homeassistant.components.lovelace.const import LOVELACE_DATA
from homeassistant.config_entries import (
    ConfigEntry, ConfigFlow, ConfigFlowResult, ConfigSubentryFlow, OptionsFlow,
    SubentryFlowResult,
)
from homeassistant.const import CONF_NAME
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.selector import (
    BooleanSelector, NumberSelector, NumberSelectorConfig, NumberSelectorMode, SelectOptionDict, SelectSelector,
    SelectSelectorConfig, SelectSelectorMode, TextSelector, TextSelectorConfig, TextSelectorType,
    TimeSelector,
)

from .alerts import (
    CONF_ALERT_AI_WAIT, CONF_ALERT_AWAY, CONF_ALERT_CAMERAS, CONF_ALERT_DELAY, CONF_ALERT_END, CONF_ALERT_OBJECTS,
    ALERT_URL_CLIP, CONF_ALERT_PHONES, CONF_ALERT_START, CONF_ALERT_URL, available_phones,
)
from .bridge_api import BridgeError, async_discover_cameras, async_get_status, async_set_turn
from .const import (
    BRIDGE_TITLE, CONF_HOST, CONF_QUALITY, CONF_SERIAL, CONF_STREAM_NAME, CONF_TURN_API_TOKEN,
    CONF_TURN_KEY_ID, DOMAIN, QUALITY_HD, QUALITY_SD, SUBENTRY_CAMERA,
)
from .frigate import TRACKED_OBJECTS
from .rtsp import stream_name_for_host, stream_name_for_serial, validate_host
from .turn import async_get_turn_credentials

TURN_GUIDE_URL = "https://github.com/mtx26/netvue-ha/wiki/acces-distant"
_TURN_SCHEMA = vol.Schema({
    vol.Optional(CONF_TURN_KEY_ID): str,
    vol.Optional(CONF_TURN_API_TOKEN): TextSelector(
        TextSelectorConfig(type=TextSelectorType.PASSWORD)),
})


async def _async_check_bridge(
    hass: HomeAssistant, key_id: str, api_token: str, previous: tuple[str, str] = ("", "")
) -> str | None:
    """Error key, after sending TURN to the bridge and testing it with Cloudflare.

    On error the bridge gets the previous TURN settings back.
    """
    if bool(key_id) != bool(api_token):
        return "turn_incomplete"
    try:
        await async_get_status(hass)
    except BridgeError:
        return "cannot_connect"
    error = None
    try:
        await async_set_turn(hass, key_id, api_token)
        if key_id:
            turn = await async_get_turn_credentials(hass)
            if turn is None or not turn.usable():
                error = "turn_unavailable"
    except BridgeError as exc:
        error = "turn_invalid" if exc.status == 400 else "cannot_connect"
    if error:
        with suppress(BridgeError):
            await async_set_turn(hass, *previous)
    return error


class NetvueConfigFlow(ConfigFlow, domain=DOMAIN):
    # Version 1: one entry per camera, before 0.6; minor version 1: camera stream
    # names not stored, before 0.18 (see migration.py).
    VERSION = 2
    MINOR_VERSION = 2

    @classmethod
    @callback
    def async_get_supported_subentry_types(
        cls, config_entry: ConfigEntry
    ) -> dict[str, type[ConfigSubentryFlow]]:
        return {SUBENTRY_CAMERA: CameraSubentryFlow}

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return AlertsOptionsFlow()

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors = {}
        if user_input is not None:
            data = {CONF_TURN_KEY_ID: user_input.get(CONF_TURN_KEY_ID, "").strip(),
                    CONF_TURN_API_TOKEN: user_input.get(CONF_TURN_API_TOKEN, "").strip()}
            if not (error := await _async_check_bridge(self.hass, *data.values())):
                return self.async_create_entry(title=BRIDGE_TITLE, data=data)
            errors["base"] = error
        return self.async_show_form(
            step_id="user", errors=errors,
            data_schema=self.add_suggested_values_to_schema(
                _TURN_SCHEMA, {CONF_TURN_KEY_ID: (user_input or {}).get(CONF_TURN_KEY_ID)}),
            description_placeholders={"turn_guide": TURN_GUIDE_URL},
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        entry = self._get_reconfigure_entry()
        errors = {}
        key_id = entry.data.get(CONF_TURN_KEY_ID, "")
        if user_input is not None:
            key_id = user_input.get(CONF_TURN_KEY_ID, "").strip()
            # An empty token keeps the stored one; an empty key turns TURN off.
            api_token = key_id and (user_input.get(CONF_TURN_API_TOKEN, "").strip()
                                    or entry.data.get(CONF_TURN_API_TOKEN, ""))
            previous = (entry.data.get(CONF_TURN_KEY_ID, ""), entry.data.get(CONF_TURN_API_TOKEN, ""))
            if not (error := await _async_check_bridge(self.hass, key_id, api_token, previous)):
                return self.async_update_and_abort(entry, data={
                    CONF_TURN_KEY_ID: key_id, CONF_TURN_API_TOKEN: api_token})
            errors["base"] = error
        return self.async_show_form(
            step_id="reconfigure", errors=errors,
            data_schema=self.add_suggested_values_to_schema(
                _TURN_SCHEMA, {CONF_TURN_KEY_ID: key_id}),
            description_placeholders={
                "token": "✓" if entry.data.get(CONF_TURN_API_TOKEN) else "—"},
        )


class AlertsOptionsFlow(OptionsFlow):
    """Phones that receive the Frigate alerts of the Netvue cameras, and which alerts."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors = {}
        if user_input is not None:
            if bool(user_input.get(CONF_ALERT_START)) == bool(user_input.get(CONF_ALERT_END)):
                return self.async_create_entry(data=user_input)
            errors[CONF_ALERT_END] = "alert_hours_incomplete"
        values = self.config_entry.options if user_input is None else user_input
        chosen = values.get(CONF_ALERT_PHONES, [])
        # A chosen phone since removed stays listed, so it can be unticked.
        phones = {service: service for service in chosen} | available_phones(self.hass)
        # Shown, not blocking: the phones apply once MQTT is set up.
        if not self.hass.config_entries.async_loaded_entries(mqtt.DOMAIN):
            errors["base"] = "mqtt_required"
        return self.async_show_form(
            step_id="init", errors=errors or None,
            # Shown as is: "{camera}" is what the page typed in contains.
            description_placeholders={"camera": "{camera}"},
            data_schema=self.add_suggested_values_to_schema(vol.Schema({
                vol.Optional(CONF_ALERT_PHONES): SelectSelector(SelectSelectorConfig(
                    options=[SelectOptionDict(value=service, label=name)
                             for service, name in phones.items()],
                    multiple=True, mode=SelectSelectorMode.LIST)),
                vol.Optional(CONF_ALERT_CAMERAS): SelectSelector(SelectSelectorConfig(
                    options=[SelectOptionDict(value=camera_id, label=camera.title)
                             for camera_id, camera in self.config_entry.subentries.items()],
                    multiple=True, mode=SelectSelectorMode.LIST)),
                vol.Optional(CONF_ALERT_OBJECTS): SelectSelector(SelectSelectorConfig(
                    # Others can be typed in, e.g. Frigate+'s "package".
                    options=TRACKED_OBJECTS, multiple=True, custom_value=True,
                    translation_key=CONF_ALERT_OBJECTS)),
                vol.Optional(CONF_ALERT_START): TimeSelector(),
                vol.Optional(CONF_ALERT_END): TimeSelector(),
                vol.Optional(CONF_ALERT_AWAY): BooleanSelector(),
                vol.Optional(CONF_ALERT_DELAY): NumberSelector(NumberSelectorConfig(
                    min=0, max=120, step=1, unit_of_measurement="min",
                    mode=NumberSelectorMode.BOX)),
                vol.Optional(CONF_ALERT_AI_WAIT): NumberSelector(NumberSelectorConfig(
                    min=0, max=120, step=1, unit_of_measurement="s",
                    mode=NumberSelectorMode.BOX)),
                vol.Optional(CONF_ALERT_URL): SelectSelector(SelectSelectorConfig(
                    # Another page of Home Assistant can be typed in.
                    options=_pages(self.hass), custom_value=True,
                    mode=SelectSelectorMode.DROPDOWN, translation_key=CONF_ALERT_URL)),
            }), values),
        )


def _pages(hass: HomeAssistant) -> list[SelectOptionDict]:
    """The alert's clip, then each dashboard, at its first view."""
    lovelace = hass.data.get(LOVELACE_DATA)
    dashboards = lovelace.dashboards.values() if lovelace else []
    return [SelectOptionDict(value=ALERT_URL_CLIP, label=ALERT_URL_CLIP)] + sorted((
        SelectOptionDict(value=f"/{dashboard.url_path or 'lovelace'}/0",
                         label=(dashboard.config or {}).get("title") or "Overview")
        for dashboard in dashboards), key=lambda page: page["label"])


_QUALITY = SelectSelector(SelectSelectorConfig(
    options=[QUALITY_HD, QUALITY_SD], translation_key=CONF_QUALITY,
    mode=SelectSelectorMode.LIST))


class CameraSubentryFlow(ConfigSubentryFlow):
    """Add a camera found by the bridge's LAN discovery or typed in, or change one."""

    _found: list[str] | None = None
    # Serial number of each camera the LAN search found, by address.
    _serials: dict[str, str | None] = {}

    def _check(self, user_input: dict[str, Any], subentry_id: str | None = None):
        """Return (name, host, error key)."""
        name = str(user_input.get(CONF_NAME, "")).strip()
        try:
            host = validate_host(str(user_input.get(CONF_HOST, "")).strip())
        except ValueError:
            return name, None, "invalid_host"
        if not name:
            return name, host, "invalid_name"
        serial = self._serials.get(host)
        if any(subentry.data[CONF_HOST] == host
               or (serial is not None and subentry.data.get(CONF_SERIAL) == serial)
               for other_id, subentry in self._get_entry().subentries.items()
               if other_id != subentry_id):
            return name, host, "already_configured"
        return name, host, None

    def _stream_name(self, host: str) -> str:
        """Named after the serial number, else after the address until it is known."""
        used = {camera.data.get(CONF_STREAM_NAME)
                for camera in self._get_entry().subentries.values()}
        serial = self._serials.get(host)
        name = base = (serial and stream_name_for_serial(serial)) or stream_name_for_host(host)
        suffix = 1
        while name in used:
            suffix += 1
            name = f"{base}_{suffix}"
        return name

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        errors = {}
        if user_input is not None:
            name, host, error = self._check(user_input)
            if not error:
                data = {CONF_HOST: host, CONF_STREAM_NAME: self._stream_name(host),
                        CONF_QUALITY: user_input[CONF_QUALITY]}
                if serial := self._serials.get(host):
                    data[CONF_SERIAL] = serial
                return self.async_create_entry(title=name, unique_id=host, data=data)
            errors["base"] = error
        if self._found is None:
            cameras = self._get_entry().subentries.values()
            configured = {subentry.data[CONF_HOST] for subentry in cameras}
            # A configured camera found at a new address is followed, not added again.
            known = {subentry.data.get(CONF_SERIAL) for subentry in cameras} - {None}
            try:
                found = self._serials = await async_discover_cameras(self.hass)
            except BridgeError:
                found, errors["base"] = {}, "discovery_failed"
            self._found = [host for host, serial in found.items()
                           if host not in configured and serial not in known]
            if not self._found and not errors:
                errors["base"] = "no_cameras"
        return self.async_show_form(
            step_id="user", errors=errors,
            data_schema=self.add_suggested_values_to_schema(vol.Schema({
                vol.Required(CONF_NAME): str,
                vol.Required(CONF_HOST): SelectSelector(SelectSelectorConfig(
                    options=self._found, custom_value=True,
                    mode=SelectSelectorMode.DROPDOWN)),
                vol.Required(CONF_QUALITY, default=QUALITY_HD): _QUALITY,
            }), user_input or {CONF_HOST: self._found[0] if len(self._found) == 1 else None}),
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        subentry = self._get_reconfigure_subentry()
        errors = {}
        if user_input is not None:
            name, host, error = self._check(user_input, subentry.subentry_id)
            if not error:
                # The update reloads the entry, which moves or restarts the bridge
                # session; the stream keeps its name. The serial number is learnt
                # again: the camera at the address may be another one.
                data = {key: value for key, value in subentry.data.items() if key != CONF_SERIAL}
                return self.async_update_and_abort(
                    self._get_entry(), subentry, title=name, unique_id=host,
                    data={**data, CONF_HOST: host, CONF_QUALITY: user_input[CONF_QUALITY]})
            errors["base"] = error
        return self.async_show_form(
            step_id="reconfigure", errors=errors,
            data_schema=self.add_suggested_values_to_schema(vol.Schema({
                vol.Required(CONF_NAME): str,
                vol.Required(CONF_HOST): str,
                vol.Required(CONF_QUALITY, default=subentry.data.get(CONF_QUALITY, QUALITY_HD)):
                    _QUALITY,
            }), user_input or {CONF_NAME: subentry.title, CONF_HOST: subentry.data[CONF_HOST]}),
        )
