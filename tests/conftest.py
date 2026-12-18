from __future__ import annotations

from unittest.mock import patch

import pytest
from bleak.backends.device import BLEDevice
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.govee_ble_zones.const import DOMAIN

from .fake_lamp import FakeBleakClient, FakeLamp

ADDRESS = "AA:BB:CC:DD:EE:FF"


@pytest.fixture(autouse=True)
def _enable_custom_integrations(enable_custom_integrations):
    yield


@pytest.fixture(autouse=True)
def _short_delays(monkeypatch):
    from custom_components.govee_ble_zones import device

    monkeypatch.setattr(device, "VERIFY_DELAY", 0.01)
    monkeypatch.setattr(device, "RETRY_DELAY", 0.01)
    monkeypatch.setattr(device, "ACK_TIMEOUT", 0.05)


@pytest.fixture
def lamp() -> FakeLamp:
    return FakeLamp()


@pytest.fixture
def mock_ble(hass: HomeAssistant, lamp: FakeLamp):
    """Patch Bluetooth: the lamp is 'in range' and connections go to the FakeLamp."""
    ble_device = BLEDevice(ADDRESS, "Govee_H1771_TEST", {})

    async def fake_establish(*_args, **_kwargs):
        return FakeBleakClient(lamp, hass.loop)

    with (
        patch(
            "custom_components.govee_ble_zones.device.bluetooth.async_ble_device_from_address",
            return_value=ble_device,
        ),
        patch(
            "custom_components.govee_ble_zones.device.bluetooth.async_address_present",
            return_value=True,
        ),
        patch(
            "custom_components.govee_ble_zones.device.establish_connection",
            side_effect=fake_establish,
        ),
        patch(
            "custom_components.govee_ble_zones.bluetooth.async_register_callback",
            return_value=lambda: None,
        ),
        patch(
            "custom_components.govee_ble_zones.bluetooth.async_track_unavailable",
            return_value=lambda: None,
        ),
    ):
        yield ble_device


@pytest.fixture
def entry(hass: HomeAssistant) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=ADDRESS,
        title="Govee Test",
        data={"address": ADDRESS, "name": "Govee Test"},
    )
    entry.add_to_hass(hass)
    return entry
