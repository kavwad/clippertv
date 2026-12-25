"""Drawing helpers for the share images: SVG text, colors, and SVG -> PNG."""

from __future__ import annotations

import json
from functools import cache
from pathlib import Path
from xml.sax.saxutils import escape

import resvg_py

FONT_DIR = Path(__file__).parent / "fonts"
FONTS = {
    "display": "Share Display",
    "wordmark": "Share Wordmark",
    "text": "Share Text",
    "bold": "Share Bold",
    "mono": "Share Mono",
}

WIDTH, HEIGHT = 1080, 1350
MARGIN = 72

PAPER = "#faf6e9"
CREAM = "#fff1d2"
WHITE = "#fffdf7"
INK = "#102f37"
TEAL = "#103e43"
RED = "#cb4023"
GOLD = "#ffc04d"


@cache
def _widths() -> dict[str, dict[str, float]]:
    return json.loads((FONT_DIR / "widths.json").read_text())


def can_draw(text: str, font: str) -> bool:
    """Whether the font has every character (there is no fallback font)."""
    return all(c in _widths()[font] for c in text)


def text_width(text: str, font: str, size: float, spacing: float = 0) -> float:
    """How wide ``text`` sets, before kerning; ``spacing`` is in ems."""
    advances = _widths()[font]
    return size * sum(advances.get(c, 0.6) + spacing for c in text)


def fit(text: str, font: str, size: float, width: float, spacing: float = 0) -> float:
    """``size``, or the largest smaller one at which ``text`` fits ``width``."""
    wide = text_width(text, font, size, spacing)
    return size if wide <= width else size * width / wide


def label(
    x: float,
    y: float,
    text: str,
    size: float,
    fill: str,
    *,
    font: str = "display",
    anchor: str = "start",
    spacing: float = 0,
    extra: str = "",
) -> str:
    """One line of text with its baseline at ``y``. ``spacing`` is in ems."""
    return (
        f'<text x="{x:.1f}" y="{y:.1f}" font-family="{FONTS[font]}"'
        f' font-size="{size:.1f}" fill="{fill}" text-anchor="{anchor}"'
        f' letter-spacing="{spacing * size:.2f}" {extra}>{escape(text)}</text>'
    )


def luminance(color: str) -> float:
    """WCAG relative luminance of #RRGGBB."""
    parts = [int(color[i : i + 2], 16) / 255 for i in (1, 3, 5)]
    r, g, b = (
        c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in parts
    )
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a: str, b: str) -> float:
    high, low = sorted((luminance(a), luminance(b)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def readable_on(color: str) -> str:
    """Ink or white, whichever reads better on ``color``.

    White is kept for the mid-tones most agencies use, where it looks right
    at the sizes set here.
    """
    return WHITE if contrast(WHITE, color) >= 2.9 else INK


def poster_color(color: str) -> str:
    """An agency's color as a full background.

    Mid-tones are darkened until white text reads on them; colors that are
    light to begin with stay as they are and take dark ink instead.
    """
    if readable_on(color) == INK:
        return color
    parts = [int(color[i : i + 2], 16) for i in (1, 3, 5)]
    while contrast(WHITE, "#{:02x}{:02x}{:02x}".format(*parts)) < 4.8:
        parts = [int(c * 0.96) for c in parts]
    return "#{:02x}{:02x}{:02x}".format(*parts)


def to_png(svg: str) -> bytes:
    """Render with our own fonts only, so it looks the same everywhere."""
    return bytes(
        resvg_py.svg_to_bytes(
            svg_string=svg,
            skip_system_fonts=True,
            font_files=[str(FONT_DIR / f"{name}.ttf") for name in FONTS],
        )
    )
