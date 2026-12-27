"""A different color for every line on the Race charts.

The rider looking is always gold, like their place tag. The next few are picked
by hand. After those, each new color is the one least like all the colors before
it, so there is no list to run out of.
"""

from __future__ import annotations

import functools
import math

OWN = "#FFAD2B"  # the place tag's (.place in style.css)
PICKED = (OWN, "#0099CC", "#00A55E", "#BA0C2F", "#6C6C6C", "#4DD0E1")

Lab = tuple[float, float, float]


@functools.cache
def rider_color(index: int) -> str:
    """The ``index``-th line's color; the same index always gets the same one."""
    if index < len(PICKED):
        return PICKED[index]
    taken = [_to_oklab(rider_color(i)) for i in range(index)]
    return max(
        _candidates(), key=lambda c: min(math.dist(_to_oklab(c), t) for t in taken)
    )


@functools.cache
def _candidates() -> tuple[str, ...]:
    """Colors that read on both the light and the dark page (OKLCH grid)."""
    colors = (
        _from_oklch(lightness / 100, chroma / 100, hue)
        for lightness in range(48, 75, 4)
        for chroma in range(9, 25, 3)
        for hue in range(0, 360, 8)
    )
    return tuple(dict.fromkeys(c for c in colors if c))


def _from_oklch(lightness: float, chroma: float, hue: float) -> str | None:
    """'#RRGGBB', or None for a color a screen can't show."""
    a = chroma * math.cos(math.radians(hue))
    b = chroma * math.sin(math.radians(hue))
    long = (lightness + 0.3963377774 * a + 0.2158037573 * b) ** 3
    medium = (lightness - 0.1055613458 * a - 0.0638541728 * b) ** 3
    short = (lightness - 0.0894841775 * a - 1.2914855480 * b) ** 3
    linear = (
        4.0767416621 * long - 3.3077115913 * medium + 0.2309699292 * short,
        -1.2684380046 * long + 2.6097574011 * medium - 0.3413193965 * short,
        -0.0041960863 * long - 0.7034186147 * medium + 1.7076147010 * short,
    )
    if not all(0 <= c <= 1 for c in linear):
        return None
    srgb = (
        12.92 * c if c <= 0.0031308 else 1.055 * c ** (1 / 2.4) - 0.055 for c in linear
    )
    return "#" + "".join(f"{round(c * 255):02X}" for c in srgb)


@functools.cache
def _to_oklab(color: str) -> Lab:
    srgb = [int(color[i : i + 2], 16) / 255 for i in (1, 3, 5)]
    r, g, b = (
        c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in srgb
    )
    long = math.cbrt(0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b)
    medium = math.cbrt(0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b)
    short = math.cbrt(0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b)
    return (
        0.2104542553 * long + 0.7936177850 * medium - 0.0040720468 * short,
        1.9779984951 * long - 2.4285922050 * medium + 0.4505937099 * short,
        0.0259040371 * long + 0.7827717662 * medium - 0.8086757660 * short,
    )
