"""Govee BLE Zones: individually controllable light zones of the Govee H1771 over Bluetooth."""

from __future__ import annotations

from homeassistant.components import bluetooth
from homeassistant.components.bluetooth import BluetoothScanningMode
from homeassistant.components.bluetooth.match import BluetoothCallbackMatcher
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_ADDRESS, CONF_NAME, Platform
from homeassistant.core import HomeAssistant

from . import gradient
from .device import GoveeH1771

PLATFORMS = [Platform.LIGHT, Platform.SELECT, Platform.NUMBER]

type GoveeConfigEntry = ConfigEntry[GoveeH1771]


async def async_setup_entry(hass: HomeAssistant, entry: GoveeConfigEntry) -> bool:
    address = entry.data[CONF_ADDRESS]
    device = GoveeH1771(hass, address, entry.data.get(CONF_NAME) or entry.title)
    entry.runtime_data = device
    device.gradient_style = entry.options.get("gradient_style", gradient.DEFAULT_STYLE)
    device.gradient_spread = int(entry.options.get("gradient_spread", gradient.DEFAULT_SPREAD))

    matcher = BluetoothCallbackMatcher(address=address, connectable=True)
    entry.async_on_unload(
        bluetooth.async_register_callback(
            hass, device.async_update_advertisement, matcher, BluetoothScanningMode.ACTIVE
        )
    )
    entry.async_on_unload(
        bluetooth.async_track_unavailable(
            hass, device.async_mark_unavailable, address, connectable=True
        )
    )
    entry.async_on_unload(device.async_shutdown)

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    # Read the real state once; failures are fine (the lamp may be used by the app).
    entry.async_create_background_task(hass, device.async_refresh(), "govee_ble_zones refresh")
    return True


async def async_unload_entry(hass: HomeAssistant, entry: GoveeConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
