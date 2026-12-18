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
from .protocol import ZONE_MASK, ProtocolError, Session, Zone

_LOGGER = logging.getLogger(__name__)

KEEPALIVE_INTERVAL = 2.0
IDLE_DISCONNECT = 30.0
HANDSHAKE_TIMEOUT = 5.0
ACK_TIMEOUT = 3.0
VERIFY_DELAY = 0.5  # quiet time after sending before the lamp state is read back
RETRY_DELAY = 1.0  # pause after a failed attempt before reconnecting
MAX_SYNC_ROUNDS = 3  # send-and-verify attempts for one target state before giving up
DEFAULT_RGB = (255, 174, 84)  # warm white, shown before the first status read
BLACK = (0, 0, 0)


class GoveeError(Exception):
    """Communication with the lamp failed."""


@dataclass
class ZoneState:
    """State of one zone (or the colour of the whole lamp)."""

    brightness: int = 100  # percent
    rgb: tuple[int, int, int] = DEFAULT_RGB
    kelvin: int | None = None  # set when the zone is in colour temperature mode
    lit: bool = True  # False: zone is dark (black), colour remembered for turning on

    @property
    def shown_rgb(self) -> tuple[int, int, int]:
        """The colour the segment actually shows."""
        return self.rgb if self.lit else BLACK


@dataclass
class LampState:
    """State of the lamp: either the target or what the lamp reported."""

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


def _mask_of(zones: list[Zone]) -> int:
    mask = 0
    for zone in zones:
        mask |= ZONE_MASK[zone]
    return mask


class GoveeH1771:
    """One lamp: connects on demand, keeps the link only while needed.

    Commands only change the target state (``self.state``). One background task sends what differs
    from the lamp, reads the lamp back after a short quiet time and sends again what it did not
    take. Fast changes therefore end in the last requested state, even if the lamp drops a command.
    """

    def __init__(self, hass: HomeAssistant, address: str, name: str) -> None:
        self.hass = hass
        self.address = address
        self.name = name
        self.state = LampState()  # target state, shown in Home Assistant
        self._lamp: LampState | None = None  # what the lamp shows; None = unknown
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
        self._sync_task: asyncio.Task | None = None
        self._target_version = 0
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
        """Connect if needed; a new connection reads the lamp state."""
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
        try:
            self._lamp = await self._read_status()
        except GoveeError:
            await self._disconnect()
            raise
        if not self._syncing:  # nothing requested: show what the lamp does
            self._adopt(self._lamp)
        self._notify()

    @callback
    def _on_disconnected(self, _client: BleakClient) -> None:
        _LOGGER.debug("%s: disconnected", self.address)
        self._session = None
        self._lamp = None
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
        self._lamp = None  # may change while we are away (Govee app, button)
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
        if self._sync_task is not None:
            self._sync_task.cancel()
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
                if self._lock.locked():
                    continue
                async with self._lock:  # never interleave with a command or a status read
                    if self.connected:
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
            if power is None:
                return
            if self._lamp is not None:
                self._lamp.power = power
            if not self._syncing and power != self.state.power:  # e.g. the button on the lamp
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
        """Send a frame and wait for the reply with the same header and command byte.

        After a timeout the caller must reconnect: a late reply would otherwise be taken for the
        reply to the next request with the same header and command byte.
        """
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

    async def _read_status(self) -> LampState:
        """Read power, brightness and the zones from the lamp."""
        power = protocol.parse_power(await self._request(protocol.QUERY_POWER))
        bri = protocol.parse_brightness(await self._request(protocol.QUERY_BRIGHTNESS))
        kelvin = protocol.parse_kelvin(await self._request(protocol.QUERY_KELVIN))
        segments = protocol.parse_segments(await self._request(protocol.QUERY_SEGMENTS))
        if power is None or bri is None or not segments:
            raise GoveeError("Unexpected status reply from lamp")
        lamp = LampState(power=power, brightness=max(1, bri))
        for zone, (brightness, rgb) in segments.items():
            st = lamp.zones[zone]
            st.brightness = max(1, brightness)
            st.rgb = rgb
            st.lit = rgb != BLACK
            if st.lit and kelvin and rgb == protocol.kelvin_to_rgb(kelvin):
                st.kelvin = kelvin
        return lamp

    def _adopt(self, lamp: LampState) -> None:
        """Make the target what the lamp shows; dark zones keep their remembered colour."""
        target = self.state
        target.power = lamp.power
        target.brightness = lamp.brightness
        for zone, actual in lamp.zones.items():
            st = target.zones[zone]
            st.brightness, st.lit = actual.brightness, actual.lit
            if not actual.lit:
                continue
            if actual.rgb != st.rgb:
                st.rgb, st.kelvin = actual.rgb, actual.kelvin
            elif st.kelvin is None:
                st.kelvin = actual.kelvin
        lit = [st for st in target.zones.values() if st.lit]
        if lit and all((s.rgb, s.kelvin) == (lit[0].rgb, lit[0].kelvin) for s in lit):
            target.whole.rgb, target.whole.kelvin = lit[0].rgb, lit[0].kelvin

    # ------------------------------------------------------------------ sync

    @property
    def _syncing(self) -> bool:
        return self._sync_task is not None and not self._sync_task.done()

    @callback
    def _request_sync(self) -> None:
        """The target changed: show it and bring the lamp there in the background."""
        self._target_version += 1
        self._notify()
        if not self._syncing:
            self._sync_task = self.hass.async_create_task(
                self._sync_loop(), f"govee_ble_zones sync {self.address}"
            )

    def _color_frame(self, rgb, kelvin, mask: int) -> bytes:
        if kelvin is not None:
            return protocol.cmd_color_temp(kelvin, mask)
        return protocol.cmd_color(rgb, mask)

    def _plan(self, lamp: LampState) -> list[tuple[bytes, Callable[[], None]]]:
        """Frames that bring the lamp to the target, each with the update of ``lamp`` it causes."""
        target = self.state
        steps: list[tuple[bytes, Callable[[], None]]] = []
        if target.power is None:
            return steps
        if target.power != lamp.power:
            power = target.power
            steps.append((protocol.cmd_power(power), lambda: setattr(lamp, "power", power)))
        if not target.power:
            return steps
        if target.brightness != lamp.brightness:
            bri = target.brightness
            steps.append((protocol.cmd_brightness(bri), lambda: setattr(lamp, "brightness", bri)))

        colours: dict[tuple, list[Zone]] = {}
        brightnesses: dict[int, list[Zone]] = {}
        for zone, st in target.zones.items():
            actual = lamp.zones[zone]
            if st.shown_rgb != actual.shown_rgb:
                colour = (st.rgb, st.kelvin) if st.lit else (BLACK, None)
                colours.setdefault(colour, []).append(zone)  # equal colours share one command
            if st.lit and st.brightness != actual.brightness:
                brightnesses.setdefault(st.brightness, []).append(zone)

        for (rgb, kelvin), zones in colours.items():

            def show_colour(zones=zones, rgb=rgb, kelvin=kelvin) -> None:
                for zone in zones:
                    self._set_color(lamp.zones[zone], rgb, kelvin)
                    lamp.zones[zone].lit = rgb != BLACK

            steps.append((self._color_frame(rgb, kelvin, _mask_of(zones)), show_colour))
        for bri, zones in brightnesses.items():

            def show_brightness(zones=zones, bri=bri) -> None:
                for zone in zones:
                    lamp.zones[zone].brightness = bri

            steps.append((protocol.cmd_segment_brightness(bri, _mask_of(zones)), show_brightness))
        return steps

    async def _send_target(self) -> None:
        """Connect and send what differs, until the lamp (as far as we know) shows the target."""
        async with self._lock:
            await self._ensure_connected()
            lamp = self._lamp
            if lamp is None:
                raise GoveeError("Lamp state unknown")
            while steps := self._plan(lamp):  # the target may move on while we send
                for frame, update in steps:
                    await self._set(frame)
                    update()

    async def _target_reached(self) -> bool:
        """Read the lamp back and compare it with the target."""
        async with self._lock:
            if self.connected:
                self._lamp = await self._read_status()
            else:
                await self._ensure_connected()  # reads the state itself
            lamp = self._lamp
        return lamp is not None and not self._plan(lamp)

    async def _sync_loop(self) -> None:
        rounds = 0
        last_error = "lamp did not take the commands"
        while rounds < MAX_SYNC_ROUNDS:
            version = self._target_version
            try:
                await self._send_target()
                await asyncio.sleep(VERIFY_DELAY)
                if await self._target_reached():
                    return
                _LOGGER.debug("%s: lamp differs from the target, sending again", self.address)
            except GoveeError as err:
                last_error = str(err)
                _LOGGER.debug("%s: sending failed: %s", self.address, err)
                async with self._lock:
                    await self._disconnect()  # a fresh session drops late replies
                await asyncio.sleep(RETRY_DELAY)
            # attempts only count while nothing new is requested
            rounds = rounds + 1 if self._target_version == version else 0
        _LOGGER.warning(
            "%s: lamp did not reach the requested state after %d attempts (%s). "
            "Check that it is in Bluetooth range and that the Govee app is closed",
            self.address,
            MAX_SYNC_ROUNDS,
            last_error,
        )
        if self._lamp is not None:
            self._adopt(self._lamp)
            self._notify()

    # ------------------------------------------------------------------ commands

    def _set_color(self, st: ZoneState, rgb, kelvin) -> None:
        if kelvin is not None:
            st.kelvin, st.rgb = kelvin, protocol.kelvin_to_rgb(kelvin)
        else:
            st.kelvin, st.rgb = None, rgb
        st.lit = True

    @callback
    def async_turn_on_zone(
        self,
        zone: Zone,
        *,
        rgb: tuple[int, int, int] | None = None,
        kelvin: int | None = None,
        brightness: int | None = None,
    ) -> None:
        """Turn on one zone, optionally with colour and/or relative brightness (percent)."""
        st = self.state.zones[zone]
        self.state.power = True
        if rgb is not None or kelvin is not None:
            self._set_color(st, rgb, kelvin)
        st.lit = True  # without a colour: the colour the zone had before it was turned off
        if brightness is not None:
            st.brightness = brightness
        self._request_sync()

    @callback
    def async_turn_off_zone(self, zone: Zone) -> None:
        """Darken one zone (colour black); the colour is remembered."""
        self.state.zones[zone].lit = False
        self._request_sync()

    @callback
    def async_turn_on_all(
        self,
        *,
        rgb: tuple[int, int, int] | None = None,
        kelvin: int | None = None,
        brightness: int | None = None,
    ) -> None:
        """Turn on the whole lamp, optionally with colour and/or overall brightness (percent)."""
        self.state.power = True
        if rgb is not None or kelvin is not None:
            self._set_color(self.state.whole, rgb, kelvin)
            for zone_state in self.state.zones.values():
                self._set_color(zone_state, rgb, kelvin)
        if brightness is not None:
            self.state.brightness = brightness
        self._request_sync()

    @callback
    def async_turn_off_all(self) -> None:
        self.state.power = False
        self._request_sync()

    # ------------------------------------------------------------------ ambilight

    @callback
    def async_ambient(self, command: AmbientCommand) -> None:
        """Take a colour for the whole lamp: night light = colour, wall bars = gradient."""
        self.state.power = command.power
        if command.power and command.brightness is not None:
            self.state.brightness = max(1, round(command.brightness / 255 * 100))
        if command.power and (command.rgb is not None or command.kelvin is not None):
            self._last_ambient = AmbientCommand(True, None, command.rgb, command.kelvin)
            style, spread = self.gradient_style, self.gradient_spread
            if command.kelvin is not None:
                walls = [(None, k) for k in gradient.wall_kelvin(style, command.kelvin, spread)]
                night = (None, command.kelvin)
            else:
                walls = [(c, None) for c in gradient.wall_colors(style, command.rgb, spread)]
                night = (command.rgb, None)
            zones = (Zone.NIGHT_LIGHT, Zone.WALL_TOP, Zone.WALL_MIDDLE, Zone.WALL_BOTTOM)
            for zone, (rgb, kelvin) in zip(zones, (night, *walls), strict=True):
                self._set_color(self.state.zones[zone], rgb, kelvin)
        self._request_sync()

    @callback
    def async_reapply_gradient(self) -> None:
        """Show a changed gradient style or strength right away (only after an ambilight colour)."""
        last = self._last_ambient
        if last is not None and self.state.power:
            self.async_ambient(last)
