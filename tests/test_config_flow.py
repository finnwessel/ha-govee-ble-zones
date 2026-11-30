from __future__ import annotations

from unittest.mock import patch

from bleak.backends.device import BLEDevice
from homeassistant.components.bluetooth import BluetoothServiceInfoBleak
from homeassistant.config_entries import SOURCE_BLUETOOTH, SOURCE_USER
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from custom_components.govee_ble_zones.const import DOMAIN

ADDRESS = "AA:BB:CC:DD:EE:FF"


def _info(name="Govee_H1771_1234", address=ADDRESS) -> BluetoothServiceInfoBleak:
    return BluetoothServiceInfoBleak(
        name=name,
        address=address,
        rssi=-60,
        manufacturer_data={},
        service_data={},
        service_uuids=[],
        source="local",
        device=BLEDevice(address, name, {}),
        advertisement=None,
        connectable=True,
        time=0,
        tx_power=None,
    )


async def test_bluetooth_discovery(hass: HomeAssistant):
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_BLUETOOTH}, data=_info()
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "bluetooth_confirm"

    with patch("custom_components.govee_ble_zones.async_setup_entry", return_value=True):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"name": "Govee Living Room"}
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Govee Living Room"
    assert result["data"] == {"address": ADDRESS, "name": "Govee Living Room"}
    assert result["result"].unique_id == ADDRESS


async def test_user_flow_lists_only_h1771(hass: HomeAssistant):
    with patch(
        "custom_components.govee_ble_zones.config_flow.async_discovered_service_info",
        return_value=[_info(), _info("Govee_H6199_0000", "11:22:33:44:55:66")],
    ):
        result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["type"] is FlowResultType.FORM
    options = result["data_schema"].schema["address"].config["options"]
    assert [o["value"] for o in options] == [ADDRESS]

    with patch("custom_components.govee_ble_zones.async_setup_entry", return_value=True):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"address": ADDRESS, "name": "Govee H1771"}
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_user_flow_without_device_aborts(hass: HomeAssistant):
    with patch(
        "custom_components.govee_ble_zones.config_flow.async_discovered_service_info",
        return_value=[],
    ):
        result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_devices_found"


async def test_already_configured_is_aborted(hass: HomeAssistant, entry):
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_BLUETOOTH}, data=_info()
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
