"""Draw the pictures in riders' emails into src/clippertv/web/static.

``email-header.png`` is the logo with its three lines run on across the email;
``email-bay.png`` is the skyline, cut off at the waterline so it stands on the
block of color below it. PNGs, since mail apps don't show SVG, at twice the
480 px an email is wide. Mail already sent keeps pointing at these names: give
a changed picture a new one if it wouldn't suit the old emails.

    uv run --with pillow python scripts/build_email_art.py
"""

import io
from pathlib import Path

import resvg_py
from PIL import Image

ROOT = Path(__file__).parent.parent
ART = ROOT / "src/clippertv/share/art"
STATIC = ROOT / "src/clippertv/web/static"
PAPER = "#faf6e9"
WIDTH = 960


def header() -> str:
    """The mark from favicon.svg, 44 px tall when the email is 480 wide."""
    end = 480 * 36 / 44
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {end} 36" fill="none"'
        ' stroke-width="4">'
        f'<path stroke="#12474a" d="M{end} 2H18a16 16 0 0 0 0 32h12"/>'
        f'<path stroke="#df4825" d="M{end} 7.5H18a10.5 10.5 0 0 0 0 21h15"/>'
        f'<path stroke="#f5a321" d="M{end} 13H18a5 5 0 0 0 0 10h17.5"/></svg>'
    )


def bay() -> str:
    art = (ART / "bay-day.svg").read_text()
    return f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 12 800 260">{art}</svg>'


def main() -> None:
    for name, svg in {"email-header": header(), "email-bay": bay()}.items():
        png = resvg_py.svg_to_bytes(svg_string=svg, width=WIDTH, background=PAPER)
        # Few colors in it: a palette makes the file a fraction of the size.
        image = Image.open(io.BytesIO(bytes(png))).convert("RGB")
        target = STATIC / f"{name}.png"
        image.quantize(128, dither=Image.Dither.NONE).save(target, optimize=True)
        print(f"{target.name}: {image.size}, {target.stat().st_size:,} bytes")


if __name__ == "__main__":
    main()
