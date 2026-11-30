"""The ambilight light: night light = colour, wall bars = gradient, few commands."""

from __future__ import annotations

from homeassistant.core import HomeAssistant

from custom_components.govee_ble_zones import gradient
from custom_components.govee_ble_zones.protocol import Zone

AMBI = "light.govee_test_ambilight"
STYLE = "select.govee_test_gradient"
SPREAD = "number.govee_test_gradient_strength"


async def _setup(hass: HomeAssistant, entry) -> None:
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()


async def _on(hass, **data):
    await hass.services.async_call("light", "turn_on", {"entity_id": AMBI, **data}, blocking=True)
    await hass.async_block_till_done()


async def test_entities_exist_with_german_ids_in_english(hass, entry, mock_ble, lamp):
    await _setup(hass, entry)
    for entity in (AMBI, STYLE, SPREAD):
        assert hass.states.get(entity) is not None, entity
    assert hass.states.get(STYLE).state == gradient.DEFAULT_STYLE
    assert float(hass.states.get(SPREAD).state) == gradient.DEFAULT_SPREAD


async def test_colour_goes_to_the_night_light_and_a_gradient_to_the_wall(
    hass, entry, mock_ble, lamp
):
    await _setup(hass, entry)
    await _on(hass, hs_color=(30, 100), brightness=153)
    from homeassistant.util import color as color_util

    rgb = tuple(int(c) for c in color_util.color_hs_to_RGB(30, 100))
    top, mid, bottom = gradient.wall_colors(
        entry.runtime_data.gradient_style, rgb, entry.runtime_data.gradient_spread
    )
    assert lamp.segment(Zone.NIGHT_LIGHT)[1] == rgb  # exactly the source colour
    assert lamp.segment(Zone.WALL_TOP)[1] == top
    assert lamp.segment(Zone.WALL_MIDDLE)[1] == mid == rgb
    assert lamp.segment(Zone.WALL_BOTTOM)[1] == bottom
    assert top != bottom
    assert lamp.brightness == 60  # overall brightness follows
    assert lamp.power is True


async def test_colour_temperature_is_a_kelvin_gradient(hass, entry, mock_ble, lamp):
    await _setup(hass, entry)
    await _on(hass, color_temp_kelvin=2700)
    top_k, mid_k, bottom_k = gradient.wall_kelvin(
        gradient.DEFAULT_STYLE, 2700, gradient.DEFAULT_SPREAD
    )
    assert top_k > mid_k == 2700 > bottom_k
    from custom_components.govee_ble_zones.protocol import kelvin_to_rgb

    assert lamp.segment(Zone.WALL_TOP)[1] == kelvin_to_rgb(top_k)
    assert lamp.segment(Zone.WALL_BOTTOM)[1] == kelvin_to_rgb(bottom_k)
    assert lamp.segment(Zone.NIGHT_LIGHT)[1] == kelvin_to_rgb(2700)


async def test_flat_style_sends_one_command_for_all_zones(hass, entry, mock_ble, lamp):
    await _setup(hass, entry)
    await hass.services.async_call(
        "select", "select_option", {"entity_id": STYLE, "option": "flat"}, blocking=True
    )
    lamp.commands.clear()
    await _on(hass, hs_color=(200, 80))
    colour_frames = [f for f in lamp.commands if f[:4].hex() == "33051501"]
    assert (
        len(colour_frames) == 1 and colour_frames[0][12:14].hex() == "0f00"
    )  # all four zones at once


async def test_gradient_needs_four_colour_commands_at_most(hass, entry, mock_ble, lamp):
    await _setup(hass, entry)
    lamp.commands.clear()
    await _on(hass, hs_color=(120, 90))
    assert len([f for f in lamp.commands if f[:4].hex() == "33051501"]) <= 4


async def test_fast_commands_are_merged_to_the_last_one(hass, entry, mock_ble, lamp):
    await _setup(hass, entry)
    lamp.commands.clear()
    for hue in (10, 60, 120, 200, 280):  # e.g. a fade or a dragged slider
        hass.async_create_task(
            hass.services.async_call(
                "light", "turn_on", {"entity_id": AMBI, "hs_color": (hue, 90)}, blocking=True
            )
        )
    await hass.async_block_till_done()
    colour_frames = [f for f in lamp.commands if f[:4].hex() == "33051501"]
    assert len(colour_frames) <= 8  # not 5 x 4: the earlier colours were skipped
    from homeassistant.util import color as color_util

    assert lamp.segment(Zone.NIGHT_LIGHT)[1] == tuple(
        int(c) for c in color_util.color_hs_to_RGB(280, 90)
    )


async def test_changing_the_style_shows_it_right_away(hass, entry, mock_ble, lamp):
    await _setup(hass, entry)
    await _on(hass, hs_color=(30, 100))
    before = lamp.segment(Zone.WALL_TOP)[1]
    await hass.services.async_call(
        "select", "select_option", {"entity_id": STYLE, "option": "analog"}, blocking=True
    )
    await hass.async_block_till_done()
    assert lamp.segment(Zone.WALL_TOP)[1] != before
    await hass.services.async_call(
        "number", "set_value", {"entity_id": SPREAD, "value": 0}, blocking=True
    )
    await hass.async_block_till_done()
    assert lamp.segment(Zone.WALL_TOP)[1] == lamp.segment(Zone.NIGHT_LIGHT)[1]  # strength 0 = flat


async def test_settings_are_stored_in_the_entry(hass, entry, mock_ble, lamp):
    await _setup(hass, entry)
    await hass.services.async_call(
        "select", "select_option", {"entity_id": STYLE, "option": "tint"}, blocking=True
    )
    await hass.services.async_call(
        "number", "set_value", {"entity_id": SPREAD, "value": 45}, blocking=True
    )
    assert entry.options == {"gradient_style": "tint", "gradient_spread": 45}
    assert entry.runtime_data.gradient_style == "tint" and entry.runtime_data.gradient_spread == 45


async def test_turn_off_and_state(hass, entry, mock_ble, lamp):
    await _setup(hass, entry)
    await _on(hass, hs_color=(0, 100), brightness=255)
    state = hass.states.get(AMBI)
    assert state.state == "on" and state.attributes["brightness"] == 255
    h, s = state.attributes["hs_color"]
    assert abs(h - 0) < 2 and s > 95
    await hass.services.async_call("light", "turn_off", {"entity_id": AMBI}, blocking=True)
    await hass.async_block_till_done()
    assert lamp.power is False and hass.states.get(AMBI).state == "off"


async def test_power_only_turn_on_keeps_colours(hass, entry, mock_ble, lamp):
    await _setup(hass, entry)
    lamp.power = False
    await entry.runtime_data._disconnect()  # reconnect so the status is read again
    await entry.runtime_data.async_refresh()
    colours = [list(s[1]) for s in lamp.segments]
    await _on(hass)
    assert lamp.power is True
    assert [list(s[1]) for s in lamp.segments] == colours
