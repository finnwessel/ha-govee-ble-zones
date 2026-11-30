import pytest

from custom_components.govee_ble_zones import gradient as g


def test_flat_and_zero_spread_keep_the_colour():
    assert g.wall_colors(g.STYLE_FLAT, (255, 140, 20)) == ((255, 140, 20),) * 3
    assert g.wall_colors(g.STYLE_SKY, (255, 140, 20), 0) == ((255, 140, 20),) * 3
    assert g.wall_kelvin(g.STYLE_SKY, 2700, 0) == (2700, 2700, 2700)


@pytest.mark.parametrize("style", [g.STYLE_ANALOG, g.STYLE_TINT, g.STYLE_SKY])
@pytest.mark.parametrize(
    "rgb", [(255, 40, 40), (255, 140, 20), (0, 200, 200), (40, 90, 255), (150, 70, 255)]
)
def test_middle_bar_keeps_the_source_and_values_are_valid(style, rgb):
    top, mid, bottom = g.wall_colors(style, rgb, 40)
    assert mid == rgb
    for colour in (top, bottom):
        assert len(colour) == 3 and all(0 <= c <= 255 for c in colour)
    assert top != bottom


def test_sky_moves_top_towards_violet_and_bottom_towards_amber():
    top, mid, bottom = g.wall_colors(g.STYLE_SKY, (255, 60, 60), 60)  # red
    h_top = g.rgb_to_oklch(top)[2]
    h_mid = g.rgb_to_oklch(mid)[2]
    h_bottom = g.rgb_to_oklch(bottom)[2]
    assert h_bottom > h_mid > 0 and h_bottom < 90  # red -> orange
    assert h_top < h_mid or h_top > 300  # red -> magenta/violet side


def test_tint_goes_from_light_to_deep():
    top, _, bottom = g.wall_colors(g.STYLE_TINT, (40, 90, 255), 60)
    assert g.rgb_to_oklch(top)[0] > g.rgb_to_oklch(bottom)[0]


def test_stronger_spread_moves_further():
    near = g.wall_colors(g.STYLE_ANALOG, (255, 140, 20), 10)
    far = g.wall_colors(g.STYLE_ANALOG, (255, 140, 20), 50)
    base_h = g.rgb_to_oklch((255, 140, 20))[2]
    dh = lambda c: abs(((g.rgb_to_oklch(c)[2] - base_h + 180) % 360) - 180)  # noqa: E731
    assert dh(far[0]) > dh(near[0])


def test_white_is_not_tinted_by_hue_styles():
    assert g.wall_colors(g.STYLE_ANALOG, (255, 255, 255), 40) == ((255, 255, 255),) * 3


def test_kelvin_is_cooler_on_top_warmer_at_the_bottom_and_clamped():
    top, mid, bottom = g.wall_kelvin(g.STYLE_SKY, 2700, 60)
    assert top > mid > bottom and mid == 2700
    top, _, bottom = g.wall_kelvin(g.STYLE_SKY, 1200, 60)
    assert bottom >= g.KELVIN_MIN
    top, _, _ = g.wall_kelvin(g.STYLE_SKY, 9800, 60)
    assert top <= g.KELVIN_MAX


def test_oklch_roundtrip():
    for rgb in [(255, 0, 0), (12, 200, 90), (250, 250, 250), (30, 30, 200)]:
        back = g.oklch_to_rgb(*g.rgb_to_oklch(rgb))
        assert all(abs(a - b) <= 1 for a, b in zip(rgb, back, strict=True))
