"""Protocol tests; the byte vectors were captured from the Govee app talking to a real H1771."""

import pytest

from custom_components.govee_ble_zones import protocol as p
from custom_components.govee_ble_zones.protocol import Zone


def test_commands_match_captured_app_frames():
    assert p.cmd_power(False).hex() == "3301000000000000000000000000000000000032"
    assert p.cmd_power(True).hex() == "3301010000000000000000000000000000000033"
    assert p.cmd_brightness(11).hex() == "33040b000000000000000000000000000000003c"
    assert p.cmd_brightness(100).hex() == "3304640000000000000000000000000000000053"
    assert p.cmd_color((255, 0, 0)).hex() == "33051501ff000000000000000f000000000000d2"
    assert (
        p.cmd_color((255, 0, 0), p.ZONE_MASK[Zone.WALL_TOP]).hex()
        == "33051501ff0000000000000004000000000000d9"
    )
    assert (
        p.cmd_color((0, 255, 0), p.ZONE_MASK[Zone.WALL_MIDDLE]).hex()
        == "3305150100ff00000000000002000000000000df"
    )
    assert (
        p.cmd_color((0, 0, 255), p.ZONE_MASK[Zone.WALL_BOTTOM]).hex()
        == "330515010000ff000000000001000000000000dc"
    )
    assert (
        p.cmd_color((255, 255, 0), p.ZONE_MASK[Zone.NIGHT_LIGHT]).hex()
        == "33051501ffff000000000000080000000000002a"
    )
    assert (
        p.cmd_segment_brightness(61, p.ZONE_MASK[Zone.NIGHT_LIGHT]).hex()
        == "330515023d080000000000000000000000000014"
    )


def test_color_temp_uses_kelvin_big_endian():
    frame = p.cmd_color_temp(1000)
    assert frame[3:9].hex() == "01ffffff03e8"
    assert p.cmd_color_temp(10000)[7:9].hex() == "2710"
    assert p.check_frame(frame)
    # values are clamped to the supported range
    assert p.cmd_color_temp(99999)[7:9] == p.cmd_color_temp(10000)[7:9]


def test_kelvin_to_rgb_is_warm_to_cold():
    warm, cold = p.kelvin_to_rgb(2000), p.kelvin_to_rgb(9000)
    assert warm[0] > warm[2] and cold[2] > cold[0]


def test_frames_are_checked():
    frame = p.cmd_brightness(50)
    assert p.check_frame(frame)
    assert not p.check_frame(frame[:-1] + b"\x00")
    assert not p.check_frame(frame[:-1])


def test_status_parsing():
    seg = p.build_frame(
        0xAA, 0xA5, bytes([1, 60, 0, 0, 255, 40, 0, 255, 0, 20, 255, 0, 0, 80, 255, 255, 0])
    )
    parsed = p.parse_segments(seg)
    assert parsed[Zone.WALL_BOTTOM] == (60, (0, 0, 255))
    assert parsed[Zone.WALL_MIDDLE] == (40, (0, 255, 0))
    assert parsed[Zone.WALL_TOP] == (20, (255, 0, 0))
    assert parsed[Zone.NIGHT_LIGHT] == (80, (255, 255, 0))
    assert p.parse_power(p.build_frame(0xAA, 0x01, b"\x01")) is True
    assert p.parse_power(p.build_frame(0xEE, 0x30, b"\x01\x00")) is False
    assert p.parse_brightness(p.build_frame(0xAA, 0x04, b"\x64")) == 100
    assert p.parse_kelvin(p.build_frame(0xAA, 0x05, bytes([0x15, 0, 0x0A, 0x8C]))) == 2700


def test_handshake_and_session_roundtrip():
    from tests.fake_lamp import FakeLamp

    lamp = FakeLamp()
    client_iv = p.new_client_iv_key()
    request = p.build_handshake(client_iv)
    assert len(request) == 36 and request[:3].hex() == "e71101"
    (reply,) = lamp.handle_write(request)
    assert len(reply) == 46
    session = p.parse_handshake_response(reply, client_iv)

    sealed = session.seal(p.cmd_brightness(42))
    assert len(sealed) == 36 and sealed[:4] == b"\x00\x00\x00\x01"
    (answer,) = lamp.handle_write(sealed)
    assert session.unseal(answer)[:3].hex() == "330400"
    assert lamp.brightness == 42


def test_tampered_packets_are_rejected():
    from tests.fake_lamp import FakeLamp

    lamp = FakeLamp()
    client_iv = p.new_client_iv_key()
    (reply,) = lamp.handle_write(p.build_handshake(client_iv))
    session = p.parse_handshake_response(reply, client_iv)
    (answer,) = lamp.handle_write(session.seal(p.QUERY_POWER))
    bad = answer[:10] + bytes([answer[10] ^ 1]) + answer[11:]
    with pytest.raises(p.ProtocolError):
        session.unseal(bad)
    with pytest.raises(p.ProtocolError):
        p.parse_handshake_response(b"\x00" * 46, client_iv)
