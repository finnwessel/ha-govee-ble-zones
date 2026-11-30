"""Connection and state handling for one Govee H1771 lamp."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from bleak import BleakClient
from bleak.exc import BleakError
from bleak_retry_connector import BleakClientWithServiceCache, establish_connection
from homeassistant.components import bluetooth
from homeassistant.components.bluetooth import BluetoothServiceInfoBleak
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback

from . import gradient, protocol
from .protocol import ALL_MASK, ZONE_MASK, ProtocolError, Session, Zone

_LOGGER = logging.getLogger(__name__)

KEEPALIVE_INTERVAL = 2.0
IDLE_DISCONNECT = 30.0
HANDSHAKE_TIMEOUT = 5.0
ACK_TIMEOUT = 3.0
DEFAULT_RGB = (255, 174, 84)  # warm white, shown before the first status read


class GoveeError(Exception):
    """Communication with the lamp failed."""


@dataclass
class ZoneState:
    """Optimistic state of one zone (or of the whole lamp)."""

    brightness: int = 100  # percent
    rgb: tuple[int, int, int] = DEFAULT_RGB
    kelvin: int | None = None  # set when the zone is in colour temperature mode
    lit: bool = True  # False: zone is dark (black), colour remembered for turning on


@dataclass
class LampState:
    """State of the lamp as far as it is known."""

    power: bool | None = None
    brightness: int = 100  # overall brightness, percent
    zones: dict[Zone, ZoneState] = field(default_factory=lambda: {z: ZoneState() for z in Zone})
    whole: ZoneState = field(default_factory=ZoneState)  # colour of "all", brightness unused


@dataclass(frozen=True, slots=True)
class AmbientCommand:
    """A colour for the whole lamp: night light = colour, wall bars = gradient."""

    power: bool
    brightness: int | None = None  # overall brightness 1..255
    rgb: tuple[int, int, int] | None = None
    kelvin: int | None = None

    def merged(self, new: AmbientCommand) -> AmbientCommand:
        """Combine with a newer command that arrived in the meantime (latest wins)."""
        if not new.power or not self.power:
            return new
        colour = new.rgb is not None or new.kelvin is not None
        return AmbientCommand(
            True,
            new.brightness if new.brightness is not None else self.brightness,
            new.rgb if colour else self.rgb,
            new.kelvin if colour else self.kelvin,
        )


class GoveeH1771:
    """One lamp: connects on demand, keeps the link only while needed."""

    def __init__(self, hass: HomeAssistant, address: str, name: str) -> None:
        self.hass = hass
        self.address = address
        self.name = name
        self.state = LampState()
        self._client: BleakClient | None = None
        self._session: Session | None = None
        self._client_iv_key = b""
        self._lock = asyncio.Lock()
        self._handshake: asyncio.Future[bytes] | None = None
        self._waiters: dict[tuple[int, int], asyncio.Future[bytes]] = {}
        self._keepalive_task: asyncio.Task | None = None
        self._last_activity = 0.0
        self._seen = False
        self._listeners: list[CALLBACK_TYPE] = []
        self.gradient_style = gradient.DEFAULT_STYLE
        self.gradient_spread = gradient.DEFAULT_SPREAD
        self._ambient_pending: AmbientCommand | None = None
        self._ambient_task: asyncio.Task | None = None
        self._last_ambient: AmbientCommand | None = None

    # ------------------------------------------------------------------ availability

    @property
    def connected(self) -> bool:
        return self._client is not None and self._client.is_connected and self._session is not None

    @property
    def available(self) -> bool:
        """Connected, or the lamp is currently seen by a Bluetooth adapter or proxy."""
        return (
            self.connected
            or self._seen
            or bluetooth.async_address_present(self.hass, self.address, connectable=True)
        )

    @callback
    def async_update_advertisement(
        self, service_info: BluetoothServiceInfoBleak, change: bluetooth.BluetoothChange
    ) -> None:
        was = self.available
        self._seen = True
        if not was:
            self._notify()

    @callback
    def async_mark_unavailable(self, service_info: BluetoothServiceInfoBleak) -> None:
        self._seen = False
        if not self.connected:
            self._notify()

    @callback
    def async_add_listener(self, update: CALLBACK_TYPE) -> CALLBACK_TYPE:
        self._listeners.append(update)

        def remove() -> None:
            self._listeners.remove(update)

        return remove

    @callback
    def _notify(self) -> None:
        for update in list(self._listeners):
            update()

    # ------------------------------------------------------------------ connection

    def _ble_device(self):
        return bluetooth.async_ble_device_from_address(self.hass, self.address, connectable=True)

    async def _ensure_connected(self) -> None:
        if self.connected:
            self._last_activity = time.monotonic()
            return
        device = self._ble_device()
        if device is None:
            raise GoveeError("Lamp not in Bluetooth range")
        try:
            client = await establish_connection(
                BleakClientWithServiceCache,
                device,
                self.name,
                self._on_disconnected,
                max_attempts=3,
                ble_device_callback=self._ble_device,
            )
        except (BleakError, TimeoutError) as err:
            raise GoveeError(f"Connection failed: {err}") from err
        self._client = client
        self._session = None
        try:
            await client.start_notify(protocol.NOTIFY_UUID, self._on_notify)
            self._client_iv_key = protocol.new_client_iv_key()
            self._handshake = self.hass.loop.create_future()
            await client.write_gatt_char(
                protocol.WRITE_UUID,
                protocol.build_handshake(self._client_iv_key),
                response=False,
            )
            reply = await asyncio.wait_for(self._handshake, HANDSHAKE_TIMEOUT)
            self._session = protocol.parse_handshake_response(reply, self._client_iv_key)
        except (BleakError, TimeoutError, ProtocolError) as err:
            await self._disconnect()
            raise GoveeError(f"Handshake failed: {err}") from err
        finally:
            self._handshake = None
        _LOGGER.debug("%s: connected", self.address)
        self._last_activity = time.monotonic()
        self._keepalive_task = self.hass.async_create_background_task(
            self._keepalive_loop(), f"govee_ble_zones keepalive {self.address}"
        )
        await self._read_status()
        self._notify()

    @callback
    def _on_disconnected(self, _client: BleakClient) -> None:
        _LOGGER.debug("%s: disconnected", self.address)
        self._session = None
        self._fail_waiters()
        if self._keepalive_task:
            self._keepalive_task.cancel()
            self._keepalive_task = None
        self._notify()

    def _fail_waiters(self) -> None:
        for waiter in self._waiters.values():
            if not waiter.done():
                waiter.set_exception(GoveeError("Disconnected"))
        self._waiters.clear()

    async def _disconnect(self) -> None:
        client, self._client, self._session = self._client, None, None
        task, self._keepalive_task = self._keepalive_task, None
        if task is not None and task is not asyncio.current_task():
            task.cancel()
        if client is not None:
            with contextlib.suppress(BleakError, TimeoutError):
                await client.disconnect()

    async def async_refresh(self) -> None:
        """Connect and read the current state from the lamp (best effort)."""
        try:
            async with self._lock:
                await self._ensure_connected()
        except GoveeError as err:
            _LOGGER.debug("%s: refresh failed: %s", self.address, err)

    async def async_shutdown(self) -> None:
        async with self._lock:
            await self._disconnect()

    async def _keepalive_loop(self) -> None:
        """Keep the encrypted link alive; give it up after a while without commands."""
        try:
            while True:
                await asyncio.sleep(KEEPALIVE_INTERVAL)
                if time.monotonic() - self._last_activity > IDLE_DISCONNECT:
                    if not self._lock.locked():
                        async with self._lock:
                            await self._disconnect()
                            self._notify()
                    return
                if not self._lock.locked() and self.connected:
                    await self._write(protocol.KEEPALIVE)
        except (GoveeError, asyncio.CancelledError):
            return

    # ------------------------------------------------------------------ io

    @callback
    def _on_notify(self, _char, data: bytearray) -> None:
        packet = bytes(data)
        if self._session is None:
            if self._handshake is not None and not self._handshake.done():
                self._handshake.set_result(packet)
            return
        try:
            frame = self._session.unseal(packet)
        except ProtocolError as err:
            _LOGGER.debug("%s: dropped packet: %s", self.address, err)
            return
        self._handle_frame(frame)

    @callback
    def _handle_frame(self, frame: bytes) -> None:
        if frame[0] == protocol.HDR_PUSH:
            power = protocol.parse_power(frame)
            if power is not None and power != self.state.power:
                self.state.power = power
                self._notify()
            return
        waiter = self._waiters.pop((frame[0], frame[1]), None)
        if waiter is not None and not waiter.done():
            waiter.set_result(frame)

    async def _write(self, frame: bytes) -> None:
        if self._client is None or self._session is None:
            raise GoveeError("Not connected")
        try:
            await self._client.write_gatt_char(
                protocol.WRITE_UUID, self._session.seal(frame), response=False
            )
        except (BleakError, TimeoutError) as err:
            raise GoveeError(f"Write failed: {err}") from err

    async def _request(self, frame: bytes) -> bytes:
        """Send a frame and wait for the reply with the same header and command byte."""
        key = (frame[0], frame[1])
        waiter: asyncio.Future[bytes] = self.hass.loop.create_future()
        self._waiters[key] = waiter
        try:
            await self._write(frame)
            return await asyncio.wait_for(waiter, ACK_TIMEOUT)
        except TimeoutError as err:
            raise GoveeError("No reply from lamp") from err
        finally:
            self._waiters.pop(key, None)

    async def _set(self, frame: bytes) -> None:
        """Send a set command and check the acknowledgement."""
        reply = await self._request(frame)
        if reply[2] != 0:
            raise GoveeError(f"Lamp rejected command {frame[:4].hex()}")
        self._last_activity = time.monotonic()

    async def _read_status(self) -> None:
        """Read power, brightness and the zones from the lamp (best effort)."""
        try:
            power = protocol.parse_power(await self._request(protocol.QUERY_POWER))
            if power is not None:
                self.state.power = power
            bri = protocol.parse_brightness(await self._request(protocol.QUERY_BRIGHTNESS))
            if bri is not None:
                self.state.brightness = max(1, bri)
            kelvin = protocol.parse_kelvin(await self._request(protocol.QUERY_KELVIN))
            segments = protocol.parse_segments(await self._request(protocol.QUERY_SEGMENTS))
        except GoveeError as err:
            _LOGGER.debug("%s: status read failed: %s", self.address, err)
            return
        if not segments:
            return
        for zone, (brightness, rgb) in segments.items():
            st = self.state.zones[zone]
            st.brightness = max(1, brightness)
            st.lit = rgb != (0, 0, 0)
            if st.lit:
                st.kelvin = kelvin if kelvin and rgb == protocol.kelvin_to_rgb(kelvin) else None
                st.rgb = rgb
        lit = [st for st in self.state.zones.values() if st.lit]
        if lit and all((s.rgb, s.kelvin) == (lit[0].rgb, lit[0].kelvin) for s in lit):
            self.state.whole.rgb, self.state.whole.kelvin = lit[0].rgb, lit[0].kelvin

    # ------------------------------------------------------------------ commands

    async def _run(self, *frames_and_updates: tuple[bytes, Callable[[], None]]) -> None:
        async with self._lock:
            await self._ensure_connected()
            for frame, update in frames_and_updates:
                await self._set(frame)
                update()
        self._notify()

    def _set_color(self, st: ZoneState, rgb, kelvin) -> None:
        if kelvin is not None:
            st.kelvin, st.rgb = kelvin, protocol.kelvin_to_rgb(kelvin)
        else:
            st.kelvin, st.rgb = None, rgb
        st.lit = True

    def _color_frame(self, rgb, kelvin, mask: int) -> bytes:
        if kelvin is not None:
            return protocol.cmd_color_temp(kelvin, mask)
        return protocol.cmd_color(rgb, mask)

    async def async_turn_on_zone(
        self,
        zone: Zone,
        *,
        rgb: tuple[int, int, int] | None = None,
        kelvin: int | None = None,
        brightness: int | None = None,
    ) -> None:
        """Turn on one zone, optionally with colour and/or relative brightness (percent)."""
        st = self.state.zones[zone]
        mask = ZONE_MASK[zone]
        steps: list[tuple[bytes, Callable[[], None]]] = []
        if self.state.power is not True:
            steps.append((protocol.cmd_power(True), lambda: setattr(self.state, "power", True)))
        if rgb is not None or kelvin is not None:
            steps.append(
                (self._color_frame(rgb, kelvin, mask), lambda: self._set_color(st, rgb, kelvin))
            )
        elif not st.lit:  # restore the colour the zone had before it was turned off
            steps.append(
                (
                    self._color_frame(st.rgb, st.kelvin, mask),
                    lambda: setattr(st, "lit", True),
                )
            )
        if brightness is not None:
            steps.append(
                (
                    protocol.cmd_segment_brightness(brightness, mask),
                    lambda: setattr(st, "brightness", brightness),
                )
            )
        await self._run(*steps)

    async def async_turn_off_zone(self, zone: Zone) -> None:
        """Darken one zone (colour black); the colour is remembered."""
        st = self.state.zones[zone]
        await self._run(
            (
                protocol.cmd_color((0, 0, 0), ZONE_MASK[zone]),
                lambda: setattr(st, "lit", False),
            )
        )

    async def async_turn_on_all(
        self,
        *,
        rgb: tuple[int, int, int] | None = None,
        kelvin: int | None = None,
        brightness: int | None = None,
    ) -> None:
        """Turn on the whole lamp, optionally with colour and/or overall brightness (percent)."""
        steps: list[tuple[bytes, Callable[[], None]]] = []
        if self.state.power is not True:
            steps.append((protocol.cmd_power(True), lambda: setattr(self.state, "power", True)))
        if rgb is not None or kelvin is not None:

            def update_colors() -> None:
                self._set_color(self.state.whole, rgb, kelvin)
                for zone_state in self.state.zones.values():
                    self._set_color(zone_state, rgb, kelvin)

            steps.append((self._color_frame(rgb, kelvin, ALL_MASK), update_colors))
        if brightness is not None:
            steps.append(
                (
                    protocol.cmd_brightness(brightness),
                    lambda: setattr(self.state, "brightness", brightness),
                )
            )
        await self._run(*steps)

    async def async_turn_off_all(self) -> None:
        await self._run((protocol.cmd_power(False), lambda: setattr(self.state, "power", False)))

    # ------------------------------------------------------------------ ambilight

    @callback
    def async_ambient(self, command: AmbientCommand) -> None:
        """Take a colour for the whole lamp; commands arriving during sending are merged."""
        self._ambient_pending = (
            command if self._ambient_pending is None else self._ambient_pending.merged(command)
        )
        if self._ambient_task is None or self._ambient_task.done():
            self._ambient_task = self.hass.async_create_task(self._ambient_loop())

    async def _ambient_loop(self) -> None:
        while self._ambient_pending is not None:
            command, self._ambient_pending = self._ambient_pending, None
            try:
                await self._apply_ambient(command)
            except GoveeError as err:
                _LOGGER.warning("%s: ambilight command failed: %s", self.address, err)

    async def _apply_ambient(self, command: AmbientCommand) -> None:
        if not command.power:
            await self.async_turn_off_all()
            return
        steps: list[tuple[bytes, Callable[[], None]]] = []
        if self.state.power is not True:
            steps.append((protocol.cmd_power(True), lambda: setattr(self.state, "power", True)))
        if command.brightness is not None:
            percent = max(1, round(command.brightness / 255 * 100))
            steps.append(
                (
                    protocol.cmd_brightness(percent),
                    lambda: setattr(self.state, "brightness", percent),
                )
            )
        if command.rgb is not None or command.kelvin is not None:
            self._last_ambient = AmbientCommand(True, None, command.rgb, command.kelvin)
            style, spread = self.gradient_style, self.gradient_spread
            if command.kelvin is not None:
                colours = [(None, k) for k in gradient.wall_kelvin(style, command.kelvin, spread)]
                night = (None, command.kelvin)
            else:
                colours = [(c, None) for c in gradient.wall_colors(style, command.rgb, spread)]
                night = (command.rgb, None)
            walls = (Zone.WALL_TOP, Zone.WALL_MIDDLE, Zone.WALL_BOTTOM)
            groups: dict[tuple, list[Zone]] = {}
            for zone, colour in zip((Zone.NIGHT_LIGHT, *walls), (night, *colours), strict=True):
                groups.setdefault(colour, []).append(zone)  # equal colours share one command
            for (rgb, kelvin), zones in groups.items():
                mask = 0
                for zone in zones:
                    mask |= ZONE_MASK[zone]

                def update(zones=zones, rgb=rgb, kelvin=kelvin) -> None:
                    for zone in zones:
                        self._set_color(self.state.zones[zone], rgb, kelvin)

                steps.append((self._color_frame(rgb, kelvin, mask), update))
        await self._run(*steps)

    @callback
    def async_reapply_gradient(self) -> None:
        """Show a changed gradient style or strength right away (only after an ambilight colour)."""
        last = self._last_ambient
        if last is not None and self.state.power:
            self.async_ambient(last)
