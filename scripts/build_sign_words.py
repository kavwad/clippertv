"""Trace the recap's destination sign words into share/art/signs.json.

The lettering is Fran Sans Tile by Emily Sneddon, drawn after the signs on Muni's
old Breda light rail cars. Only the outlines of the few words we show are kept
here, not the font, which has to be passed in:

    uv run --with fonttools python scripts/build_sign_words.py FranSans-Tile.otf
"""

import json
import sys
from pathlib import Path

from fontTools.pens.svgPathPen import SVGPathPen
from fontTools.pens.transformPen import TransformPen
from fontTools.ttLib import TTFont

from clippertv.analytics.recap import SIGNS

OUT = Path(__file__).parent.parent / "src/clippertv/share/art/signs.json"


def main() -> None:
    font = TTFont(sys.argv[1])
    glyphs, cmap = font.getGlyphSet(), font.getBestCmap()
    em = font["head"].unitsPerEm
    words = {}
    for word in SIGNS:
        pen = SVGPathPen(glyphs, ntos=lambda v: f"{v:.0f}")
        x = 0
        for letter in word:
            glyph = glyphs[cmap[ord(letter)]]
            glyph.draw(TransformPen(pen, (1, 0, 0, -1, x, 0)))
            x += glyph.width
        words[word] = {"width": x, "em": em, "path": pen.getCommands()}
    OUT.write_text(json.dumps(words, indent=1) + "\n")
    print(f"{OUT.name}: {OUT.stat().st_size:,} bytes, {len(words)} words")


if __name__ == "__main__":
    main()
