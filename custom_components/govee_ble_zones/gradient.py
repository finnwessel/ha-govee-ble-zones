"""Colour gradients for the wall zones of a multi-zone lamp (pure Python, no HA imports).

The night light takes the source colour 1:1. A gradient for the three wall bars (top, middle,
bottom) is derived from the same colour. The maths runs in OKLCH, which keeps lightness and chroma
perceptually even while the hue moves.
"""

from __future__ import annotations

import math

RGB = tuple[int, int, int]

STYLE_FLAT = "flat"
STYLE_ANALOG = "analog"
STYLE_TINT = "tint"
STYLE_SKY = "sky"
STYLES = (STYLE_SKY, STYLE_ANALOG, STYLE_TINT, STYLE_FLAT)
DEFAULT_STYLE = STYLE_SKY
DEFAULT_SPREAD = 30
MAX_SPREAD = 60

KELVIN_MIN = 1000
KELVIN_MAX = 10000
_SKY_TOP_HUE = 290.0  # towards violet
_SKY_BOTTOM_HUE = 55.0  # towards warm amber


def _lin(c: float) -> float:
    c /= 255
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def _gam(c: float) -> int:
    c = max(0.0, min(1.0, c))
    return round(255 * (12.92 * c if c <= 0.0031308 else 1.055 * c ** (1 / 2.4) - 0.055))


def rgb_to_oklch(rgb: RGB) -> tuple[float, float, float]:
    r, g, b = (_lin(c) for c in rgb)
    l = (0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b) ** (1 / 3)
    m = (0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b) ** (1 / 3)
    s = (0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b) ** (1 / 3)
    lightness = 0.2104542553 * l + 0.793617785 * m - 0.0040720468 * s
    a = 1.9779984951 * l - 2.428592205 * m + 0.4505937099 * s
    bb = 0.0259040371 * l + 0.7827717662 * m - 0.808675766 * s
    return lightness, math.hypot(a, bb), math.degrees(math.atan2(bb, a)) % 360


def oklch_to_rgb(lightness: float, chroma: float, hue: float) -> RGB:
    """Convert to sRGB; reduce the chroma until the colour fits into the sRGB gamut."""
    for _ in range(30):
        a = chroma * math.cos(math.radians(hue))
        b = chroma * math.sin(math.radians(hue))
        l = (lightness + 0.3963377774 * a + 0.2158037573 * b) ** 3
        m = (lightness - 0.1055613458 * a - 0.0638541728 * b) ** 3
        s = (lightness - 0.0894841775 * a - 1.291485548 * b) ** 3
        r = 4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s
        g = -1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s
        bl = -0.0041960863 * l - 0.7034186147 * m + 1.707614701 * s
        if all(-0.001 <= c <= 1.001 for c in (r, g, bl)):
            return _gam(r), _gam(g), _gam(bl)
        chroma *= 0.93
    gray = _gam(lightness**3)
    return gray, gray, gray


def _wrap(hue: float) -> float:
    return hue % 360


def _toward(hue: float, target: float, fraction: float) -> float:
    delta = ((target - hue + 540) % 360) - 180
    return _wrap(hue + delta * fraction)


def wall_colors(style: str, rgb: RGB, spread: int = DEFAULT_SPREAD) -> tuple[RGB, RGB, RGB]:
    """Top, middle and bottom wall bar colours for a source colour (the middle one stays)."""
    spread = max(0, min(MAX_SPREAD, spread))
    grey = max(rgb) - min(rgb) < 8  # no hue to move (white is handled in kelvin)
    if style == STYLE_FLAT or spread == 0 or (grey and style != STYLE_TINT):
        return rgb, rgb, rgb
    lightness, chroma, hue = rgb_to_oklch(rgb)
    k = spread / MAX_SPREAD
    if style == STYLE_ANALOG:
        return (
            oklch_to_rgb(lightness, chroma, _wrap(hue - spread)),
            rgb,
            oklch_to_rgb(lightness, chroma, _wrap(hue + spread)),
        )
    if style == STYLE_TINT:
        return (
            oklch_to_rgb(min(0.97, lightness + 0.12 * k), chroma * (1 - 0.4 * k), hue),
            rgb,
            oklch_to_rgb(max(0.05, lightness - 0.10 * k), chroma * (1 + 0.15 * k), hue),
        )
    if style == STYLE_SKY:
        return (
            oklch_to_rgb(lightness, chroma, _toward(hue, _SKY_TOP_HUE, 0.55 * k)),
            rgb,
            oklch_to_rgb(lightness, chroma, _toward(hue, _SKY_BOTTOM_HUE, 0.55 * k)),
        )
    return rgb, rgb, rgb


def wall_kelvin(style: str, kelvin: int, spread: int = DEFAULT_SPREAD) -> tuple[int, int, int]:
    """Top, middle and bottom colour temperature: cooler at the top, warmer at the bottom."""
    spread = max(0, min(MAX_SPREAD, spread))
    if style == STYLE_FLAT or spread == 0:
        return kelvin, kelvin, kelvin
    delta = spread / MAX_SPREAD * 1500
    if style == STYLE_TINT:
        delta *= 0.4
    clamp = lambda k: int(max(KELVIN_MIN, min(KELVIN_MAX, round(k / 50) * 50)))  # noqa: E731
    return clamp(kelvin + delta), kelvin, clamp(kelvin - delta)
