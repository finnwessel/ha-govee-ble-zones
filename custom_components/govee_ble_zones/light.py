"""Light entities: one per zone plus one for the whole lamp."""

from __future__ import annotations

from typing import Any

from homeassistant.components.light import (
    ATTR_BRIGHTNESS,
    ATTR_COLOR_TEMP_KELVIN,
    ATTR_HS_COLOR,
    ATTR_RGB_COLOR,
    ColorMode,
    LightEntity,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import color as color_util

from . import GoveeConfigEntry
from .const import DOMAIN
from .device import AmbientCommand, GoveeError, GoveeH1771, ZoneState
from .protocol import KELVIN_MAX, KELVIN_MIN, SKU, Zone

PARALLEL_UPDATES = 1


def _to_percent(brightness: int) -> int:
    return max(1, round(brightness * 100 / 255))


def _to_brightness(percent: int) -> int:
    return max(1, min(255, round(percent * 255 / 100)))


async def async_setup_entry(
    hass: HomeAssistant, entry: GoveeConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    device = entry.runtime_data
    async_add_entities(
        [GoveeAllLight(device), GoveeAmbilight(device)]
        + [GoveeZoneLight(device, zone) for zone in Zone]
    )


class _GoveeLight(LightEntity):
    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_supported_color_modes = {ColorMode.COLOR_TEMP, ColorMode.RGB}
    _attr_min_color_temp_kelvin = KELVIN_MIN
    _attr_max_color_temp_kelvin = KELVIN_MAX

    def __init__(self, device: GoveeH1771, key: str) -> None:
        self._device = device
        self._attr_unique_id = f"{device.address}_{key}"
        self._attr_translation_key = key
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, device.address)},
            name=device.name,
            manufacturer="Govee",
            model=SKU.decode(),
        )

    @property
    def available(self) -> bool:
        return self._device.available

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(self._device.async_add_listener(self._handle_update))

    @callback
    def _handle_update(self) -> None:
        self.async_write_ha_state()

    @property
    def _color_state(self) -> ZoneState:
        raise NotImplementedError

    @property
    def color_mode(self) -> ColorMode:
        return ColorMode.COLOR_TEMP if self._color_state.kelvin else ColorMode.RGB

    @property
    def rgb_color(self) -> tuple[int, int, int] | None:
        return None if self._color_state.kelvin else self._color_state.rgb

    @property
    def color_temp_kelvin(self) -> int | None:
        return self._color_state.kelvin

    @staticmethod
    def _color_args(kwargs: dict[str, Any]) -> dict[str, Any]:
        args: dict[str, Any] = {}
        if ATTR_RGB_COLOR in kwargs:
            args["rgb"] = tuple(kwargs[ATTR_RGB_COLOR])
        elif ATTR_COLOR_TEMP_KELVIN in kwargs:
            args["kelvin"] = int(kwargs[ATTR_COLOR_TEMP_KELVIN])
        return args

    async def _guard(self, coro) -> None:
        try:
            await coro
        except GoveeError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="communication_failed",
                translation_placeholders={"error": str(err)},
            ) from err


class GoveeZoneLight(_GoveeLight):
    """One zone: relative brightness and colour; "off" darkens the zone."""

    def __init__(self, device: GoveeH1771, zone: Zone) -> None:
        super().__init__(device, zone.value)
        self._zone = zone

    @property
    def _color_state(self) -> ZoneState:
        return self._device.state.zones[self._zone]

    @property
    def is_on(self) -> bool | None:
        if self._device.state.power is None:
            return None
        return self._device.state.power and self._color_state.lit

    @property
    def brightness(self) -> int:
        return _to_brightness(self._color_state.brightness)

    async def async_turn_on(self, **kwargs: Any) -> None:
        brightness = kwargs.get(ATTR_BRIGHTNESS)
        await self._guard(
            self._device.async_turn_on_zone(
                self._zone,
                brightness=_to_percent(brightness) if brightness is not None else None,
                **self._color_args(kwargs),
            )
        )

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._guard(self._device.async_turn_off_zone(self._zone))


class GoveeAllLight(_GoveeLight):
    """The whole lamp: power, overall brightness and one colour for all zones."""

    def __init__(self, device: GoveeH1771) -> None:
        super().__init__(device, "all")

    @property
    def _color_state(self) -> ZoneState:
        return self._device.state.whole

    @property
    def is_on(self) -> bool | None:
        return self._device.state.power

    @property
    def brightness(self) -> int:
        return _to_brightness(self._device.state.brightness)

    async def async_turn_on(self, **kwargs: Any) -> None:
        brightness = kwargs.get(ATTR_BRIGHTNESS)
        await self._guard(
            self._device.async_turn_on_all(
                brightness=_to_percent(brightness) if brightness is not None else None,
                **self._color_args(kwargs),
            )
        )

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._guard(self._device.async_turn_off_all())


class GoveeAmbilight(_GoveeLight):
    """Takes one colour like any lamp: night light = colour, wall bars = gradient from it.

    Made to be a follower of a room's ambilight: the gradient style and strength are set with the
    select and number entities of this lamp.
    """

    _attr_supported_color_modes = {ColorMode.COLOR_TEMP, ColorMode.HS}

    def __init__(self, device: GoveeH1771) -> None:
        super().__init__(device, "ambilight")

    @property
    def _color_state(self) -> ZoneState:
        return self._device.state.zones[Zone.NIGHT_LIGHT]

    @property
    def is_on(self) -> bool | None:
        return self._device.state.power

    @property
    def brightness(self) -> int:
        return _to_brightness(self._device.state.brightness)

    @property
    def color_mode(self) -> ColorMode:
        return ColorMode.COLOR_TEMP if self._color_state.kelvin else ColorMode.HS

    @property
    def hs_color(self) -> tuple[float, float] | None:
        st = self._color_state
        return None if st.kelvin else color_util.color_RGB_to_hs(*st.rgb)

    @property
    def rgb_color(self) -> None:
        return None

    async def async_turn_on(self, **kwargs: Any) -> None:
        rgb = kelvin = None
        if ATTR_HS_COLOR in kwargs:
            rgb = tuple(int(c) for c in color_util.color_hs_to_RGB(*kwargs[ATTR_HS_COLOR]))
        elif ATTR_RGB_COLOR in kwargs:
            rgb = tuple(kwargs[ATTR_RGB_COLOR])
        elif ATTR_COLOR_TEMP_KELVIN in kwargs:
            kelvin = int(kwargs[ATTR_COLOR_TEMP_KELVIN])
        self._device.async_ambient(AmbientCommand(True, kwargs.get(ATTR_BRIGHTNESS), rgb, kelvin))

    async def async_turn_off(self, **kwargs: Any) -> None:
        self._device.async_ambient(AmbientCommand(False))
