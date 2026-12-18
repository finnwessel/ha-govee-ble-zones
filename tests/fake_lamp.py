"""A simulated H1771 that speaks the real (encrypted) protocol, for tests."""

from __future__ import annotations

import os

from custom_components.govee_ble_zones import protocol as p
from custom_components.govee_ble_zones.protocol import Zone


class FakeLamp:
    def __init__(self) -> None:
        self.mac = os.urandom(6)
        self.device_iv = os.urandom(8)
        self.key = p.derive_device_key(p.SKU, self.mac)
        self.client_iv: bytes | None = None
        self.counter = 0
        self.power = True
        self.brightness = 100
        self.kelvin = 2700
        # per segment index: [brightness, rgb]
        self.segments = [[100, (255, 174, 84)] for _ in range(4)]
        self.commands: list[bytes] = []  # decrypted non-keepalive frames from the host
        self.handshakes = 0
        self.swallow_sets = 0  # next n set commands: acknowledged but not carried out
        self.drop_sets = 0  # next n set commands: lost (no acknowledgement)

    # ----- transport
    def handle_write(self, data: bytes) -> list[bytes]:
        if data[:3] == bytes([0xE7, 0x11, 0x01]):
            return [self._handshake(data)]
        frame = self._unseal(data)
        if frame[:2] == bytes([p.HDR_GET, 0x00]):
            return [self._seal(frame)]
        self.commands.append(frame)
        if frame[0] == p.HDR_SET and self.drop_sets:
            self.drop_sets -= 1
            return []
        if frame[0] == p.HDR_SET and self.swallow_sets:
            self.swallow_sets -= 1
            return [self._seal(p.build_frame(frame[0], frame[1], bytes([0])))]
        return [self._seal(f) for f in self._process(frame)]

    def _handshake(self, data: bytes) -> bytes:
        self.handshakes += 1
        self.client_iv = p._gcm_decrypt(p._K_HANDSHAKE, data[3:15], data[16:], data[:16])
        self.counter = 0
        iv = os.urandom(12)
        header = bytes([0xE7, 0x11, 0x00]) + iv
        plain = self.device_iv + p.SKU + self.mac
        return header + p._gcm_encrypt(p._K_HANDSHAKE, iv, plain, header)

    def _unseal(self, packet: bytes) -> bytes:
        ctr = packet[:4]
        return p._gcm_decrypt(self.key, self.client_iv + ctr, packet[4:], ctr)

    def _seal(self, frame: bytes) -> bytes:
        self.counter += 1
        ctr = self.counter.to_bytes(4, "big")
        return ctr + p._gcm_encrypt(self.key, self.device_iv + ctr, frame, ctr)

    # ----- behaviour
    def _process(self, f: bytes) -> list[bytes]:
        ack = p.build_frame(f[0], f[1], bytes([0]))
        if f[0] == p.HDR_SET:
            if f[1] == 0x01:
                self.power = f[2] == 1
                return [p.build_frame(p.HDR_PUSH, 0x30, bytes([1, int(self.power)])), ack]
            if f[1] == 0x04:
                self.brightness = f[2]
            elif f[1] == 0x05 and f[2] == 0x15 and f[3] == 0x01:
                mask = int.from_bytes(f[12:14], "little")
                rgb = tuple(f[4:7])
                if rgb == (255, 255, 255):  # colour temperature: kelvin + tint colour
                    self.kelvin = int.from_bytes(f[7:9], "big")
                    rgb = tuple(f[9:12])
                for i in range(4):
                    if mask & (1 << i):
                        self.segments[i][1] = rgb
            elif f[1] == 0x05 and f[2] == 0x15 and f[3] == 0x02:
                mask = int.from_bytes(f[5:7], "little")
                for i in range(4):
                    if mask & (1 << i):
                        self.segments[i][0] = f[4]
            return [ack]
        if f[0] == p.HDR_GET:
            if f[1] == 0x01:
                return [p.build_frame(p.HDR_GET, 0x01, bytes([int(self.power)]))]
            if f[1] == 0x04:
                return [p.build_frame(p.HDR_GET, 0x04, bytes([self.brightness]))]
            if f[1] == 0x05:
                return [
                    p.build_frame(
                        p.HDR_GET, 0x05, bytes([0x15, 0]) + self.kelvin.to_bytes(2, "big")
                    )
                ]
            if f[1] == 0xA5:
                body = bytes([1]) + b"".join(bytes([b, *rgb]) for b, rgb in self.segments)
                return [p.build_frame(p.HDR_GET, 0xA5, body)]
        return []

    def segment(self, zone: Zone) -> list:
        return self.segments[p.SEGMENT_ORDER.index(zone)]


class FakeBleakClient:
    """Stands in for BleakClient and routes writes to a FakeLamp."""

    def __init__(self, lamp: FakeLamp, loop) -> None:
        self.lamp = lamp
        self.loop = loop
        self.is_connected = True
        self._cb = None

    async def start_notify(self, _uuid, callback) -> None:
        self._cb = callback

    async def write_gatt_char(self, _uuid, data, response=False) -> None:
        for reply in self.lamp.handle_write(bytes(data)):
            self.loop.call_soon(self._cb, None, bytearray(reply))

    async def disconnect(self) -> None:
        self.is_connected = False
