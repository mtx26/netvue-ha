"""Explicit restart of a camera session, to reconnect without waiting for the bridge."""

from homeassistant.components.button import ButtonDeviceClass, ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .bridge_api import BridgeError, async_start_camera, async_stop_camera
from .const import DOMAIN
from .coordinator import NetvueEntity

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    coordinator = entry.runtime_data
    for subentry_id in coordinator.cameras:
        async_add_entities([NetvueRestartButton(coordinator, subentry_id, "restart")],
                           config_subentry_id=subentry_id)


class NetvueRestartButton(NetvueEntity, ButtonEntity):
    _attr_translation_key = "restart_session"
    _attr_device_class = ButtonDeviceClass.RESTART
    _attr_entity_category = EntityCategory.CONFIG

    @property
    def available(self) -> bool:
        data = self.data
        return (super().available and data is not None and data.session is not None
                and data.session.state != "stopping")

    async def async_press(self) -> None:
        data = self.data
        try:
            # A supervised session is stopped first, to reconnect from scratch.
            if data is not None and data.session is not None \
                    and data.session.state == "supervising":
                await async_stop_camera(self.hass, self.camera.host)
            await async_start_camera(self.hass, self.camera.host, self.camera.stream_name)
        except BridgeError as exc:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="restart_failed",
                translation_placeholders={"error": str(exc)},
            ) from exc
        await self.coordinator.async_request_refresh()
