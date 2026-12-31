"""Draw the pictures in riders' emails into src/clippertv/web/static.

``email-logo.png`` is the mark and the wordmark, as on top of the site;
``email-bay.png`` is the skyline, cut off at the waterline so it stands on the
block of color below it. PNGs, since mail apps don't show SVG, at two or
three times the size they're shown. Mail already sent keeps pointing at these
names: give a changed picture a new one if it wouldn't suit the old emails.

    uv run --with pillow python scripts/build_email_art.py
"""

import io
from pathlib import Path

import resvg_py
from PIL import Image

from clippertv.share.draw import FONT_DIR, label

ROOT = Path(__file__).parent.parent
ART = ROOT / "src/clippertv/share/art"
STATIC = ROOT / "src/clippertv/web/static"
PAPER = "#faf6e9"
INK, RED = "#102f37", "#cb4023"


def logo() -> str:
    """The site's header: the mark from favicon.svg, and the wordmark."""
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 160 36">'
        '<g fill="none" stroke-width="4">'
        '<path stroke="#12474a" d="M43 2H18a16 16 0 0 0 0 32h12"/>'
        '<path stroke="#df4825" d="M40.5 7.5H18a10.5 10.5 0 0 0 0 21h15"/>'
        '<path stroke="#f5a321" d="M38 13H18a5 5 0 0 0 0 10h17.5"/></g>'
        + label(51, 26.8, "Clipper", 25, INK, font="wordmark", spacing=-0.02)
        + label(128.2, 26.8, "TV", 25, RED, font="wordmark", spacing=-0.02)
        + "</svg>"
    )


def bay() -> str:
    art = (ART / "bay-day.svg").read_text()
    return f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 12 800 260">{art}</svg>'


def main() -> None:
    for name, svg, width in (("email-logo", logo(), 480), ("email-bay", bay(), 960)):
        png = resvg_py.svg_to_bytes(
            svg_string=svg,
            width=width,
            background=PAPER,
            skip_system_fonts=True,
            font_files=[str(FONT_DIR / "wordmark.ttf")],
        )
        # Few colors in it: a palette makes the file a fraction of the size.
        image = Image.open(io.BytesIO(bytes(png))).convert("RGB")
        target = STATIC / f"{name}.png"
        image.quantize(128, dither=Image.Dither.NONE).save(target, optimize=True)
        print(f"{target.name}: {image.size}, {target.stat().st_size:,} bytes")


if __name__ == "__main__":
    main()
