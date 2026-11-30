"""Gradient style of the ambilight light."""

from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import GoveeConfigEntry, gradient
from .const import DOMAIN
from .protocol import SKU

CONF_STYLE = "gradient_style"


async def async_setup_entry(
    hass: HomeAssistant, entry: GoveeConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    async_add_entities([GradientStyleSelect(entry)])


class GradientStyleSelect(SelectEntity):
    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_translation_key = "gradient_style"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_options = list(gradient.STYLES)

    def __init__(self, entry: GoveeConfigEntry) -> None:
        self._entry, self._device = entry, entry.runtime_data
        self._attr_unique_id = f"{self._device.address}_gradient_style"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, self._device.address)}, name=self._device.name, model=SKU.decode()
        )

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(self._device.async_add_listener(self._changed))

    @callback
    def _changed(self) -> None:
        self.async_write_ha_state()

    @property
    def current_option(self) -> str:
        return self._device.gradient_style

    async def async_select_option(self, option: str) -> None:
        self._device.gradient_style = option
        self.hass.config_entries.async_update_entry(
            self._entry, options={**self._entry.options, CONF_STYLE: option}
        )
        self._device.async_reapply_gradient()
        self.async_write_ha_state()
