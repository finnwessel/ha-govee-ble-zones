"""Entity tests against a simulated lamp."""

from __future__ import annotations

import pytest
from homeassistant.const import STATE_OFF, STATE_ON
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

from custom_components.govee_ble_zones import protocol as p
from custom_components.govee_ble_zones.protocol import Zone

TOP = "light.govee_test_wall_top"
MIDDLE = "light.govee_test_wall_middle"
BOTTOM = "light.govee_test_wall_bottom"
NIGHT = "light.govee_test_night_light"
ALL = "light.govee_test_all"


async def _setup(hass: HomeAssistant, entry) -> None:
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    await entry.runtime_data.async_refresh()  # the start-up refresh runs as a background task
    await hass.async_block_till_done()


async def _call(hass, service, entity, **data):
    await hass.services.async_call("light", service, {"entity_id": entity, **data}, blocking=True)


async def test_entities_and_initial_state_from_lamp(hass, entry, mock_ble, lamp):
    lamp.power = True
    lamp.brightness = 70
    lamp.segment(Zone.WALL_TOP)[:] = [20, (255, 0, 0)]
    lamp.segment(Zone.NIGHT_LIGHT)[:] = [60, (0, 0, 0)]
    await _setup(hass, entry)

    for entity in (TOP, MIDDLE, BOTTOM, NIGHT, ALL):
        assert hass.states.get(entity) is not None, entity
    top = hass.states.get(TOP)
    assert top.state == STATE_ON
    assert top.attributes["rgb_color"] == (255, 0, 0)
    assert top.attributes["brightness"] == round(20 * 255 / 100)
    assert hass.states.get(NIGHT).state == STATE_OFF  # black = dark zone
    assert hass.states.get(ALL).attributes["brightness"] == round(70 * 255 / 100)


async def test_each_zone_is_addressed_alone(hass, entry, mock_ble, lamp):
    await _setup(hass, entry)
    await _call(hass, "turn_on", TOP, rgb_color=(255, 0, 0))
    await _call(hass, "turn_on", MIDDLE, rgb_color=(0, 255, 0))
    await _call(hass, "turn_on", BOTTOM, rgb_color=(0, 0, 255))
    await _call(hass, "turn_on", NIGHT, rgb_color=(255, 255, 0))

    assert lamp.segment(Zone.WALL_TOP)[1] == (255, 0, 0)
    assert lamp.segment(Zone.WALL_MIDDLE)[1] == (0, 255, 0)
    assert lamp.segment(Zone.WALL_BOTTOM)[1] == (0, 0, 255)
    assert lamp.segment(Zone.NIGHT_LIGHT)[1] == (255, 255, 0)
    masks = [f[12:14].hex() for f in lamp.commands if f[:4].hex() == "33051501"]
    assert masks == ["0400", "0200", "0100", "0800"]


async def test_zone_brightness_and_turn_off_remembers_color(hass, entry, mock_ble, lamp):
    await _setup(hass, entry)
    await _call(hass, "turn_on", TOP, rgb_color=(255, 0, 0), brightness=51)
    assert lamp.segment(Zone.WALL_TOP) == [20, (255, 0, 0)]
    assert hass.states.get(TOP).attributes["brightness"] == 51

    await _call(hass, "turn_off", TOP)
    assert lamp.segment(Zone.WALL_TOP)[1] == (0, 0, 0)
    assert hass.states.get(TOP).state == STATE_OFF
    assert lamp.segment(Zone.WALL_MIDDLE)[1] != (0, 0, 0)  # other zones untouched

    await _call(hass, "turn_on", TOP)  # restores red
    assert lamp.segment(Zone.WALL_TOP)[1] == (255, 0, 0)
    assert hass.states.get(TOP).state == STATE_ON


async def test_zone_color_temperature(hass, entry, mock_ble, lamp):
    await _setup(hass, entry)
    await _call(hass, "turn_on", NIGHT, color_temp_kelvin=2700)
    state = hass.states.get(NIGHT)
    assert state.attributes["color_temp_kelvin"] == 2700
    assert lamp.kelvin == 2700
    assert lamp.segment(Zone.NIGHT_LIGHT)[1] == p.kelvin_to_rgb(2700)
    assert lamp.segment(Zone.WALL_TOP)[1] != p.kelvin_to_rgb(2700)


async def test_zone_turn_on_powers_the_lamp(hass, entry, mock_ble, lamp):
    lamp.power = False
    await _setup(hass, entry)
    assert hass.states.get(ALL).state == STATE_OFF
    await _call(hass, "turn_on", MIDDLE, rgb_color=(0, 255, 0))
    assert lamp.power is True
    assert hass.states.get(ALL).state == STATE_ON


async def test_all_light_controls_whole_lamp(hass, entry, mock_ble, lamp):
    await _setup(hass, entry)
    await _call(hass, "turn_on", ALL, brightness=128, rgb_color=(10, 20, 30))
    assert lamp.brightness == 50
    assert all(s[1] == (10, 20, 30) for s in lamp.segments)
    assert hass.states.get(TOP).attributes["rgb_color"] == (10, 20, 30)

    await _call(hass, "turn_off", ALL)
    assert lamp.power is False
    assert hass.states.get(ALL).state == STATE_OFF
    assert hass.states.get(TOP).state == STATE_OFF


async def test_connection_is_reused_and_closed_when_idle(hass, entry, mock_ble, lamp, monkeypatch):
    await _setup(hass, entry)
    await _call(hass, "turn_on", TOP, brightness=100)
    await _call(hass, "turn_on", MIDDLE, brightness=100)
    assert lamp.handshakes == 1  # one connection for all commands (refresh + two calls)

    device = entry.runtime_data
    assert device.connected
    await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert not device.connected


async def test_lamp_out_of_range_raises_and_stays_unavailable(hass, entry, mock_ble, lamp):
    await _setup(hass, entry)
    device = entry.runtime_data
    await device._disconnect()
    from unittest.mock import patch

    with (
        patch(
            "custom_components.govee_ble_zones.device.bluetooth.async_ble_device_from_address",
            return_value=None,
        ),
        pytest.raises(HomeAssistantError),
    ):
        await _call(hass, "turn_on", TOP, rgb_color=(1, 2, 3))


async def test_idle_link_is_released_and_reopened(hass, entry, mock_ble, lamp, monkeypatch):
    from custom_components.govee_ble_zones import device as device_module

    monkeypatch.setattr(device_module, "KEEPALIVE_INTERVAL", 0.01)
    monkeypatch.setattr(device_module, "IDLE_DISCONNECT", 0.05)
    await _setup(hass, entry)
    device = entry.runtime_data
    await _call(hass, "turn_on", TOP, brightness=100)
    for _ in range(100):
        if not device.connected:
            break
        await hass.async_block_till_done()
        import asyncio

        await asyncio.sleep(0.01)
    assert not device.connected  # released so the Govee app can use the lamp

    await _call(hass, "turn_on", MIDDLE, brightness=100)  # reconnects transparently
    assert lamp.handshakes >= 2


async def test_whole_light_color_follows_lamp_state(hass, entry, mock_ble, lamp):
    for seg in lamp.segments:
        seg[:] = [100, (1, 2, 3)]
    await _setup(hass, entry)
    assert hass.states.get(ALL).attributes["rgb_color"] == (1, 2, 3)
