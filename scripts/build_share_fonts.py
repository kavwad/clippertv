"""Build the fonts the share images are drawn with (src/clippertv/share/fonts).

The image renderer reads TTF files only, not the site's woff2, and needs one
static file per weight. The recap page needs the mono one too, which goes in
the site's static folder as woff2. Also writes widths.json (advance widths in
ems), which ``share/draw.py`` uses to fit text. All three families are OFL.

    uv run --with 'fonttools[woff]' python scripts/build_share_fonts.py
"""

from __future__ import annotations

import io
import json
from pathlib import Path

import requests
from fontTools import subset
from fontTools.ttLib import TTFont
from fontTools.varLib.instancer import instantiateVariableFont

ROOT = Path(__file__).resolve().parent.parent / "src/clippertv"
OUT = ROOT / "share/fonts"
WEB_MONO = ROOT / "web/static/jetbrains-mono-latin-700-normal.woff2"
SOURCE = "https://raw.githubusercontent.com/google/fonts/main/ofl"
LATIN = [*range(0x20, 0x180), *map(ord, "‘’“”–—…↔")]

# file name -> (source, axis values for a variable font, characters)
FONTS: dict[str, tuple[str, dict[str, float], list[int]]] = {
    "display": ("barlowcondensed/BarlowCondensed-ExtraBold.ttf", {}, LATIN),
    "wordmark": ("barlow/Barlow-BlackItalic.ttf", {}, sorted(map(ord, "CliperTV"))),
    "text": ("dmsans/DMSans%5Bopsz,wght%5D.ttf", {"wght": 500, "opsz": 14}, LATIN),
    "bold": ("dmsans/DMSans%5Bopsz,wght%5D.ttf", {"wght": 700, "opsz": 14}, LATIN),
    "mono": ("jetbrainsmono/JetBrainsMono%5Bwght%5D.ttf", {"wght": 700}, LATIN),
}


def main() -> None:
    widths = {}
    for name, (source, axes, chars) in FONTS.items():
        reply = requests.get(f"{SOURCE}/{source}", timeout=60)
        reply.raise_for_status()
        font = TTFont(io.BytesIO(reply.content))
        if axes:
            font = instantiateVariableFont(font, axes)
        options = subset.Options()
        options.layout_features = ["kern", "mark", "mkmk", "ccmp", "locl"]
        subsetter = subset.Subsetter(options)
        subsetter.populate(unicodes=chars)
        subsetter.subset(font)
        _rename(font, f"Share {name.title()}")
        font.save(OUT / f"{name}.ttf")
        em = font["head"].unitsPerEm
        widths[name] = {
            chr(code): round(font["hmtx"][glyph][0] / em, 4)
            for code, glyph in sorted(font.getBestCmap().items())
        }
    mono = TTFont(OUT / "mono.ttf")
    mono.flavor = "woff2"
    mono.save(WEB_MONO)
    (OUT / "widths.json").write_text(json.dumps(widths, ensure_ascii=False) + "\n")


def _rename(font: TTFont, family: str) -> None:
    """Each file is its own regular-weight family, so a name picks one file."""
    names = font["name"]
    for name_id in (16, 17, 21, 22, 25):
        names.removeNames(nameID=name_id)
    for name_id, value in (
        (1, family),
        (2, "Regular"),
        (4, family),
        (6, family.replace(" ", "")),
    ):
        names.setName(value, name_id, 3, 1, 0x409)
    font["OS/2"].usWeightClass = 400
    font["OS/2"].fsSelection = 0x40
    font["head"].macStyle = 0


if __name__ == "__main__":
    main()
