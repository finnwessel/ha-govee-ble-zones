"""Govee H1771 BLE protocol (encryption v2, AES-GCM).

Pure Python: no Home Assistant and no Bluetooth imports, so it can be tested on its own.
See docs/PROTOCOL.md for the byte layouts.
"""

from __future__ import annotations

import math
import os
from dataclasses import dataclass
from enum import StrEnum

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

SERVICE_UUID = "00010203-0405-0607-0809-0a0b0c0d1910"
NOTIFY_UUID = "00010203-0405-0607-0809-0a0b0c0d2b10"
WRITE_UUID = "00010203-0405-0607-0809-0a0b0c0d2b11"

LOCAL_NAME_PREFIX = "Govee_H1771"
SKU = b"H1771"

# App-global constants of the Govee Home app (published by the community, identical on all devices).
_K_HANDSHAKE = bytes.fromhex("FC03783C7C42CB83E202A1643648AFF6")
_K_DEVICE = bytes.fromhex("AE028B630BAE6ECC4BFF1B249E22F955")
TAG_LEN = 12
FRAME_LEN = 20

KELVIN_MIN = 1000
KELVIN_MAX = 10000


class ProtocolError(Exception):
    """Invalid or undecryptable data from the lamp."""


class Zone(StrEnum):
    """Individually addressable lamp zones."""

    WALL_TOP = "wall_top"
    WALL_MIDDLE = "wall_middle"
    WALL_BOTTOM = "wall_bottom"
    NIGHT_LIGHT = "night_light"


# Segment mask: one bit per segment (16 bit, little-endian in the packet).
ZONE_MASK: dict[Zone, int] = {
    Zone.WALL_BOTTOM: 0x01,
    Zone.WALL_MIDDLE: 0x02,
    Zone.WALL_TOP: 0x04,
    Zone.NIGHT_LIGHT: 0x08,
}
ALL_MASK = 0x0F
# Order of the segments in the status reply (segment i = bit i).
SEGMENT_ORDER: tuple[Zone, ...] = (
    Zone.WALL_BOTTOM,
    Zone.WALL_MIDDLE,
    Zone.WALL_TOP,
    Zone.NIGHT_LIGHT,
)

HDR_SET = 0x33
HDR_GET = 0xAA
HDR_PUSH = 0xEE


# --------------------------------------------------------------------------- frames


def xor_checksum(data: bytes) -> int:
    """XOR of all bytes."""
    value = 0
    for byte in data:
        value ^= byte
    return value


def build_frame(header: int, command: int, payload: bytes = b"") -> bytes:
    """Build a 20-byte plaintext frame: header, command, payload, zero padding, XOR checksum."""
    body = (bytes([header, command]) + payload).ljust(FRAME_LEN - 1, b"\0")
    if len(body) != FRAME_LEN - 1:
        raise ValueError("payload too long")
    return body + bytes([xor_checksum(body)])


def check_frame(frame: bytes) -> bool:
    """True if the frame has the right length and checksum."""
    return len(frame) == FRAME_LEN and xor_checksum(frame[:-1]) == frame[-1]


def _mask(mask: int) -> bytes:
    return mask.to_bytes(2, "little")


def cmd_power(on: bool) -> bytes:
    return build_frame(HDR_SET, 0x01, bytes([1 if on else 0]))


def cmd_brightness(percent: int) -> bytes:
    """Overall brightness 0..100 %."""
    return build_frame(HDR_SET, 0x04, bytes([_pct(percent)]))


def cmd_color(rgb: tuple[int, int, int], mask: int = ALL_MASK) -> bytes:
    return build_frame(HDR_SET, 0x05, bytes([0x15, 0x01, *rgb, 0, 0, 0, 0, 0]) + _mask(mask))


def cmd_color_temp(kelvin: int, mask: int = ALL_MASK) -> bytes:
    kelvin = max(KELVIN_MIN, min(KELVIN_MAX, kelvin))
    return build_frame(
        HDR_SET,
        0x05,
        bytes([0x15, 0x01, 0xFF, 0xFF, 0xFF])
        + kelvin.to_bytes(2, "big")
        + bytes(kelvin_to_rgb(kelvin))
        + _mask(mask),
    )


def cmd_segment_brightness(percent: int, mask: int) -> bytes:
    """Relative brightness 0..100 % of the segments selected by the mask."""
    return build_frame(HDR_SET, 0x05, bytes([0x15, 0x02, _pct(percent)]) + _mask(mask))


QUERY_POWER = build_frame(HDR_GET, 0x01)
QUERY_BRIGHTNESS = build_frame(HDR_GET, 0x04)
QUERY_SEGMENTS = build_frame(HDR_GET, 0xA5, bytes([1]))
QUERY_KELVIN = build_frame(HDR_GET, 0x05, bytes([0x15]))
KEEPALIVE = build_frame(HDR_GET, 0x00)


def _pct(value: int) -> int:
    return max(0, min(100, int(value)))


def kelvin_to_rgb(kelvin: int) -> tuple[int, int, int]:
    """Approximate RGB tint of a colour temperature (the app sends it as second RGB)."""
    t = max(KELVIN_MIN, min(KELVIN_MAX, kelvin)) / 100
    red = 255.0 if t <= 66 else 329.698727446 * (t - 60) ** -0.1332047592
    if t <= 66:
        green = 99.4708025861 * math.log(t) - 161.1195681661
    else:
        green = 288.1221695283 * (t - 60) ** -0.0755148492
    if t >= 66:
        blue = 255.0
    elif t <= 19:
        blue = 0.0
    else:
        blue = 138.5177312231 * math.log(t - 10) - 305.0447927307
    return tuple(max(0, min(255, round(c))) for c in (red, green, blue))  # type: ignore[return-value]


# --------------------------------------------------------------------------- status parsing


def parse_power(frame: bytes) -> bool | None:
    """Power state from a status reply (aa 01) or push (ee 30 01)."""
    if frame[0] == HDR_GET and frame[1] == 0x01:
        return frame[2] == 1
    if frame[0] == HDR_PUSH and frame[1] == 0x30 and frame[2] == 0x01:
        return frame[3] == 1
    return None


def parse_brightness(frame: bytes) -> int | None:
    if frame[0] == HDR_GET and frame[1] == 0x04:
        return frame[2]
    return None


def parse_kelvin(frame: bytes) -> int | None:
    if frame[0] == HDR_GET and frame[1] == 0x05 and frame[2] == 0x15:
        return int.from_bytes(frame[4:6], "big")
    return None


def parse_segments(frame: bytes) -> dict[Zone, tuple[int, tuple[int, int, int]]] | None:
    """Per zone (brightness percent, rgb) from a segment status reply (aa a5 01)."""
    if frame[0] != HDR_GET or frame[1] != 0xA5 or frame[2] != 0x01:
        return None
    result: dict[Zone, tuple[int, tuple[int, int, int]]] = {}
    for index, zone in enumerate(SEGMENT_ORDER):
        bri, red, green, blue = frame[3 + index * 4 : 7 + index * 4]
        result[zone] = (bri, (red, green, blue))
    return result


# --------------------------------------------------------------------------- crypto


def _gcm_encrypt(key: bytes, iv: bytes, plaintext: bytes, aad: bytes) -> bytes:
    encryptor = Cipher(algorithms.AES(key), modes.GCM(iv)).encryptor()
    encryptor.authenticate_additional_data(aad)
    ciphertext = encryptor.update(plaintext) + encryptor.finalize()
    return ciphertext + encryptor.tag[:TAG_LEN]


def _gcm_decrypt(key: bytes, iv: bytes, data: bytes, aad: bytes) -> bytes:
    if len(data) <= TAG_LEN:
        raise ProtocolError("frame too short")
    ciphertext, tag = data[:-TAG_LEN], data[-TAG_LEN:]
    decryptor = Cipher(algorithms.AES(key), modes.GCM(iv, tag, min_tag_length=TAG_LEN)).decryptor()
    decryptor.authenticate_additional_data(aad)
    try:
        return decryptor.update(ciphertext) + decryptor.finalize()
    except InvalidTag as err:
        raise ProtocolError("authentication failed") from err


def derive_device_key(sku: bytes, mac_wire_order: bytes) -> bytes:
    """AES-128-ECB(K_DEVICE) over SKU || MAC, zero padded to one block."""
    block = (sku + mac_wire_order).ljust(16, b"\0")
    encryptor = Cipher(algorithms.AES(_K_DEVICE), modes.ECB()).encryptor()
    return encryptor.update(block) + encryptor.finalize()


def new_client_iv_key() -> bytes:
    return os.urandom(8)


def build_handshake(client_iv_key: bytes, iv: bytes | None = None) -> bytes:
    """First write after connecting: e7 11 01 | iv | taglen | GCM(client ivKey)."""
    iv = iv or os.urandom(12)
    header = bytes([0xE7, 0x11, 0x01]) + iv + bytes([TAG_LEN])
    return header + _gcm_encrypt(_K_HANDSHAKE, iv, client_iv_key, header)


@dataclass
class Session:
    """Encrypted session after a successful handshake."""

    key: bytes
    client_iv_key: bytes
    device_iv_key: bytes
    sku: bytes = SKU
    _counter: int = 0

    def seal(self, frame: bytes) -> bytes:
        """Encrypt a 20-byte frame for the lamp (counter | ciphertext | tag)."""
        self._counter += 1
        counter = self._counter.to_bytes(4, "big")
        return counter + _gcm_encrypt(self.key, self.client_iv_key + counter, frame, counter)

    def unseal(self, packet: bytes) -> bytes:
        """Decrypt a packet from the lamp into a 20-byte frame."""
        if len(packet) < 4 + TAG_LEN + 1:
            raise ProtocolError("packet too short")
        counter = packet[:4]
        frame = _gcm_decrypt(self.key, self.device_iv_key + counter, packet[4:], counter)
        if not check_frame(frame):
            raise ProtocolError("bad frame checksum")
        return frame


def parse_handshake_response(packet: bytes, client_iv_key: bytes) -> Session:
    """Parse e7 11 00 | iv | GCM(device ivKey, SKU, MAC) and derive the session."""
    if len(packet) < 16 or packet[:3] != bytes([0xE7, 0x11, 0x00]):
        raise ProtocolError("unexpected handshake reply")
    plain = _gcm_decrypt(_K_HANDSHAKE, packet[3:15], packet[15:], packet[:15])
    if len(plain) != 19:
        raise ProtocolError("unexpected handshake payload")
    device_iv_key, sku, mac = plain[:8], plain[8:13], plain[13:19]
    if sku != SKU:
        raise ProtocolError(f"unsupported model {sku!r}")
    return Session(derive_device_key(sku, mac), client_iv_key, device_iv_key, sku)
