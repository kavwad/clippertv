"""Draw the Bay panorama: writes web/templates/partials/bay_svg.html.

    uv run python scripts/build_bay_scene.py

The scene looks southwest from the water off Treasure Island, so the landmarks sit
in their real order, left to right: Bay Bridge, downtown, Sutro Tower, Telegraph
Hill, Golden Gate. It's a stack of same-size SVGs, so the browser can slide the
moving ones around without repainting the detailed ones. Colors are the `--bay-*`
variables in style.css, which has a day and a night set; anything in class "night"
shows only after dark. Units are the scene's own: 800 by 450.
"""

import math
import random
from pathlib import Path

from clippertv.config import config

OUT = Path(__file__).parent.parent / "src/clippertv/web/templates/partials/bay_svg.html"
SHORE = 272.0
DECK = 392.0  # top of the viaduct in front

Point = tuple[float, float]


def num(value: float) -> str:
    """A coordinate, as short as it can be written."""
    text = f"{value:.1f}".rstrip("0").rstrip(".")
    return "0" if text == "-0" else text


def poly(*points: Point) -> str:
    """A closed shape through these points, as path data."""
    first, *rest = points
    path = f"M{num(first[0])} {num(first[1])}"
    last = first
    for x, y in rest:
        if num(y) == num(last[1]):
            path += f"H{num(x)}"
        elif num(x) == num(last[0]):
            path += f"V{num(y)}"
        else:
            path += f"L{num(x)} {num(y)}"
        last = (x, y)
    return path + "z"


def rect(x: float, y: float, w: float, h: float) -> str:
    return f"M{num(x)} {num(y)}h{num(w)}v{num(h)}h{num(-w)}z"


def dot(x: float, y: float, r: float) -> str:
    d = num(2 * r)
    return f"M{num(x - r)} {num(y)}a{num(r)} {num(r)} 0 1 0 {d} 0a{num(r)} {num(r)} 0 1 0-{d} 0z"


class Art:
    """SVG markup in painting order; neighbours of one color share a path."""

    def __init__(self) -> None:
        self.parts: list[tuple[str, str]] = []

    def fill(self, color: str, *shapes: str) -> None:
        self._add(f'fill="{self._paint(color)}"', "".join(shapes))

    def line(self, color: str, width: float, *shapes: str, extra: str = "") -> None:
        attrs = f'fill="none" stroke="{self._paint(color)}" stroke-width="{num(width)}"'
        self._add(attrs + (f" {extra}" if extra else ""), "".join(shapes))

    def raw(self, markup: str) -> None:
        self.parts.append(("", markup))

    def _paint(self, color: str) -> str:
        if color.startswith(("#", "url", "currentColor", "none")):
            return color
        return f"var(--bay-{color})"

    def _add(self, attrs: str, data: str) -> None:
        if self.parts and self.parts[-1][0] == attrs:
            data = self.parts.pop()[1] + data
        self.parts.append((attrs, data))

    def __str__(self) -> str:
        return "".join(
            f'<path {attrs} d="{body}"/>' if attrs else body
            for attrs, body in self.parts
        )


def night(art: Art) -> str:
    return f'<g class="night">{art}</g>'


# ---------- Sky ----------


def shard(x: float, y: float, w: float, h: float, lean: float = 0.6) -> str:
    """A long sliver with pointed ends, thickest `lean` of the way along."""
    x, w = round(x), round(w)
    top, low = round(w * lean), round(w * 0.4)
    return (
        f"M{x} {num(y)}l{top}-{num(h / 2)} {w - top} {num(h / 2)}"
        f" {low - w} {num(h / 2)}z"
    )


def sky() -> str:
    a = Art()
    stars = Art()
    rng = random.Random(4)
    spots = [(143, 70), (40, 40), (675, 48), (300, 44), (740, 120)]
    for x, y in spots:
        stars.raw(f'<use href="#bay-star" x="{x}" y="{y}"/>')
    small = []
    while len(small) < 30:
        x, y = rng.uniform(8, 795), rng.uniform(8, 170)
        if math.hypot(x - 470, y - 168) > 168:
            small.append(dot(x, y, rng.choice([0.8, 1, 1, 1.4, 1.9])))
    stars.fill("star", *small)
    a.raw(f'<g class="night bay-stars" fill="var(--bay-star)">{stars}</g>')

    # The sun: flat bands of ink that thin out toward the horizon.
    sun = Art()
    for color, top in [("sun1", 10), ("sun2", 84), ("sun3", 138), ("sun4", 184)]:
        sun.fill(color, rect(310, top, 320, 330 - top))
    # Slivers of the band above cut into each one below, like a screen print.
    sun.fill("sun1", shard(330, 92, 170, 3), shard(520, 99, 120, 2.4))
    sun.fill("sun2", shard(420, 146, 210, 3), shard(318, 154, 110, 2.4))
    sun.fill("sun3", shard(316, 192, 150, 3), shard(500, 199, 130, 2.6))
    sun.fill("sun3", shard(330, 212, 280, 2.4), shard(330, 226, 280, 1.8))
    sun.fill(
        "paper",
        poly((315, 78), (478, 76), (420, 80.5), (315, 83)),
        poly((630, 109), (512, 112), (560, 114), (630, 115)),
        poly((315, 130), (398, 131), (360, 134), (315, 135)),
        poly((630, 162), (560, 164), (630, 166)),
    )
    a.raw(f'<g clip-path="url(#bay-sun)">{sun}</g>')
    return str(a)


def clouds() -> str:
    a = Art()
    for x, y, w, h in [
        (176, 104, 176, 5),
        (232, 95, 92, 3),
        (214, 111, 80, 2),
        (586, 78, 150, 5),
        (640, 87, 130, 3),
        (612, 70, 60, 2),
        (30, 84, 110, 3),
        (60, 91, 60, 1.6),
    ]:
        a.fill("cloud", shard(x, y, w, h, 0.7))
    return str(a)


def gull(x: float, y: float, s: float, turn: float) -> str:
    return (
        f'<use href="#bay-gull" transform="translate({num(x)} {num(y)})'
        f' rotate({num(turn)}) scale({num(s)})"/>'
    )


# ---------- The far shore and the city ----------


def golden_gate(a: Art) -> None:
    """The Golden Gate Bridge from the east, small and far off."""
    deck, base, top = 243.0, 268.0, 186.0
    t1, t2 = 700.0, 756.0

    def cable(x0: float, y0: float, x1: float, y1: float, low: float) -> str:
        mid = (x0 + x1) / 2
        ctrl = 2 * low - (y0 + y1) / 2
        return f"M{num(x0)} {num(y0)}Q{num(mid)} {num(ctrl)} {num(x1)} {num(y1)}"

    a.line(
        "gate",
        0.5,
        *(
            f"M{num(x)} {num(y)}V{num(deck)}"
            for x in [t1 + 4 + i * 3.7 for i in range(14)]
            for y in [top + 1 + (deck - 5 - top) * (1 - ((x - 728) / 28) ** 2)]
        ),
    )
    a.line(
        "gate",
        1.3,
        cable(t1, top, t2, top, deck - 4),
        f"M{num(t1)} {num(top)}Q690 222 672 {num(deck)}",
        f"M{num(t2)} {num(top)}Q762 220 772 {num(deck)}",
    )
    for x in (t1, t2):
        # Two legs, stepping in as they rise, with the portal struts between.
        a.fill(
            "gate",
            rect(x - 4, 212, 2.8, base - 212),
            rect(x + 1.2, 212, 2.8, base - 212),
            rect(x - 3.6, top, 2, 27),
            rect(x + 1.6, top, 2, 27),
            *(rect(x - 3.6, y, 7.2, 2.4) for y in (top, 198, 210, 223)),
        )
        a.fill("gate2", rect(x + 2.6, top, 1.2, base - top))
        a.fill("city5", rect(x - 6, base - 3, 12, 4))
    a.fill("gate", rect(666, deck, 104, 2.6))
    a.line("gate2", 0.8, "M666 246.4H770")


def tower(
    a: Art,
    x: float,
    w: float,
    top: float,
    lit: str,
    shade: str,
    skin: str = "",
    split: float = 0.42,
    base: float = SHORE,
) -> None:
    """A plain box of a building: a lit face, a shaded face, a window pattern."""
    mid = x + w * split
    a.fill(lit, rect(x, top, mid - x, base - top))
    a.fill(shade, rect(mid, top, x + w - mid, base - top))
    if skin:
        a.fill(f"url(#bay-{skin})", rect(x + 1, top + 2.4, w - 2, base - top - 4))


def far_city() -> str:
    """Hills, Sutro Tower and the back rows of downtown."""
    a = Art()
    # Marin, then the city's own hills.
    a.fill(
        "hill1",
        (
            "M640 272L664 254 690 247 712 240 730 228 744 224 757 213 768 210 779 222 786 240"
            " 794 258 799 272z"
        ),
    )
    a.fill("hill2", "M748 272L760 254 769 238 778 233 785 246 793 262 799 272z")
    golden_gate(a)
    # The headland the far end runs into.
    a.fill("hill2", "M762 272L766 244 773 231 779 229 786 246 793 262 799 272z")
    a.fill(
        "hill1",
        (
            "M96 272L140 262 182 258 221 249 259 246 300 238 340 240 430 232 505 228"
            " 530 212Q541 203 552 212L566 222Q580 201 594 212L618 230 652 241 700 262"
            " 716 272z"
        ),
    )
    a.fill(
        "hill2",
        (
            "M200 272L262 260 330 252 500 246 552 224 580 216Q598 222 612 240L660 256"
            " 690 272z"
        ),
    )
    # Sutro Tower: three legs pinched at the waist, three masts.
    a.line(
        "city5",
        1.7,
        "M573 214Q579 190 577.5 176L576 166V134M589 214Q583 190 584.5 176L586 166V134",
        "M581 214V128",
    )
    a.line(
        "city5",
        1.1,
        "M575.6 166h10.8M577 178h8M576.6 191h8.8M574.6 204h12.8",
        "M576 166l5 12 5-12M577.6 191l3.4 13 3.4-13",
    )
    a.fill(
        "gate",
        rect(575.2, 134, 1.7, 9),
        rect(580.1, 128, 1.7, 9),
        rect(585.1, 134, 1.7, 9),
        rect(575.2, 150, 1.7, 7),
        rect(580.1, 146, 1.7, 7),
        rect(585.1, 150, 1.7, 7),
    )

    # Back row, pale with distance.
    back = [
        (318, 13, 214),
        (334, 10, 198),
        (352, 14, 190),
        (366, 12, 206),
        (407, 11, 158),
        (421, 13, 172),
        (438, 12, 150),
        (456, 15, 166),
        (474, 9, 148),
        (486, 13, 178),
        (501, 12, 190),
        (524, 16, 168),
        (541, 12, 186),
        (553, 13, 206),
        (566, 12, 218),
        (300, 12, 230),
    ]
    for x, w, top in back:
        tower(a, x, w, top, "city1", "city1b", "fins" if w > 12 else "")
    a.fill(
        "city1",
        rect(440, 145, 2, 6),
        rect(528, 164, 7, 5),
        rect(356, 186, 5, 5),
        rect(424, 168, 6, 5),
    )
    return str(a)


def crown_tower(a: Art) -> None:
    """Salesforce Tower: a tapering, rounded shaft with an open lattice crown."""
    x, top = 382.0, 62.0
    left = f"M{num(x - 17)} 272V150Q{num(x - 17)} 84 {num(x - 9)} 68"
    a.fill("city2", left + f"Q{num(x - 6)} {num(top)} {num(x)} {num(top)}V272z")
    a.fill(
        "city4",
        (
            f"M{num(x)} 272V{num(top)}Q{num(x + 6)} {num(top)} {num(x + 9)} 68"
            f"Q{num(x + 17)} 84 {num(x + 17)} 150V272z"
        ),
    )
    # Sunshades wrap the shaft floor by floor, closer together near the crown.
    bands = []
    for i in range(30):
        y = 92 + i * 5.4
        half = 17 if y > 140 else 17 - 7.5 * ((140 - y) / 72) ** 2
        bands.append(f"M{num(x - half + 0.6)} {num(y)}H{num(x + half - 0.6)}")
    a.line("city3", 0.7, *bands)
    a.line("city1", 0.6, *(f"M{num(x + dx)} 88V262" for dx in (-11, -5.5)))
    a.line("city5", 0.6, *(f"M{num(x + dx)} 88V262" for dx in (5.5, 11)))
    a.line(
        "glass",
        0.9,
        "M371.6 74V88M375 69V88M378.4 66V88M382 65V88M385.6 66V88"
        "M389 69V88M392.4 74V88M370.6 88H393.4M371.2 80H392.8M373.6 73H390.4",
    )


def pyramid(a: Art) -> None:
    """The Transamerica Pyramid, wings and all."""
    x, top = 510.0, 72.0
    a.fill("city2", poly((x, top), (x - 21, 262), (x, 262)))
    a.fill("city4", poly((x, top), (x + 21, 262), (x, 262)))
    rows = []
    for i in range(27):
        y = 122 + i * 5
        half = (y - top) / 190 * 21 - 0.8
        rows.append(f"M{num(x - half)} {num(y)}H{num(x + half)}")
    a.line("city1", 0.9, *rows, extra='stroke-dasharray="1.6 1"')
    # The spire is solid; the wings hold the elevators and stairs.
    a.fill("glass", poly((x, top), (x - 4.4, 112), (x, 112)))
    a.fill("city1", poly((x, top), (x + 4.4, 112), (x, 112)))
    a.fill(
        "city3", poly((x - 8.6, 150), (x - 12.6, 154), (x - 17.6, 226), (x - 17, 226))
    )
    a.fill(
        "city5", poly((x + 8.6, 150), (x + 12.6, 154), (x + 17.6, 226), (x + 17, 226))
    )


def city() -> str:
    a = Art()
    # South of Market: One Rincon Hill's pair, then the Transbay towers.
    a.fill("city2", "M296 272V170Q296 163 301 162V272z")
    a.fill("city4", "M301 272V162Q309 161 309 170V272z")
    a.fill("url(#bay-floors)", rect(297, 168, 11, 100))
    a.fill("city2", "M312 272V190Q312 184 316 183V272z")
    a.fill("city4", "M316 272V183Q323 182 323 190V272z")
    a.fill("url(#bay-floors)", rect(313, 189, 9, 80))
    tower(a, 326, 13, 176, "city3", "city4", "grid")
    # Millennium Tower's cut-glass top.
    a.fill("city2", poly((341, 272), (341, 141), (348, 134), (349, 272)))
    a.fill("city4", poly((349, 272), (348, 134), (357, 140), (357, 272)))
    a.line("city1", 0.6, "M343 146L355 200M355 150L343 204M343 200L355 254")
    a.fill("url(#bay-floors)", rect(342, 150, 14, 116))
    # 181 Fremont: exposed bracing and a needle.
    a.fill("city3", poly((357.4, 272), (359, 108), (366, 100), (366, 272)))
    a.fill("city5", poly((366, 272), (366, 100), (372, 106), (373, 272)))
    a.line(
        "glass",
        0.7,
        "M359 112L372 146 358.4 180 372.6 214 358 248M372 112L359 146"
        " 372.4 180 358.2 214 373 248",
    )
    a.line("city5", 1.1, "M366 101V80")
    crown_tower(a)
    # Financial District.
    tower(a, 402, 15, 138, "city3", "city5", "grid")
    a.fill("city4", rect(405, 133, 9, 6))
    # 345 California: the "tweezers".
    tower(a, 419, 18, 132, "city2", "city4", "fins")
    a.line("city5", 1.4, "M422 132V113M434 132V113")
    a.fill("city5", rect(420.6, 124, 3, 9), rect(432.6, 124, 3, 9))
    # 555 California: dark, broad and sawtoothed.
    a.fill("city4", "M441 272V121h4v-4h5v-3h22v3h4v4h3V272z")
    a.fill("city5", "M462 272V114h10v3h4v4h3V272z")
    a.line(
        "city3",
        1.1,
        *(
            f"M{x} {y}V270"
            for x, y in [(444, 123), (448, 119), (452, 116), (456, 116), (460, 116)]
        ),
    )
    a.line(
        "city4",
        1.1,
        *(
            f"M{x} {y}V270"
            for x, y in [(465, 116), (469, 116), (473, 119), (476.5, 123)]
        ),
    )
    tower(a, 483, 14, 158, "city3", "city4", "grid")
    pyramid(a)
    tower(a, 532, 15, 184, "city3", "city4", "grid")
    tower(a, 548, 13, 204, "city2", "city4", "fins")
    # The Embarcadero Center's four thin slabs, stepping down to the water.
    for x, w, top in [(484, 17, 192), (463, 17, 180), (441, 16, 198), (421, 15, 206)]:
        a.fill(
            "city2", rect(x, top + 6, 4, SHORE - top), rect(x + 4, top, 4, SHORE - top)
        )
        a.fill("city3", rect(x + 8, top, w - 12, SHORE - top))
        a.fill("city5", rect(x + w - 4, top + 6, 4, SHORE - top))
        a.fill("url(#bay-floors)", rect(x + 0.6, top + 8, w - 1.2, 60))
    # Lower blocks in front.
    for x, w, top, skin in [
        (300, 18, 232, "grid"),
        (319, 16, 222, "floors"),
        (336, 21, 230, "grid"),
        (358, 18, 218, "floors"),
        (377, 17, 232, "grid"),
        (395, 13, 224, "fins"),
        (409, 12, 236, "grid"),
        (501, 19, 228, "floors"),
        (521, 20, 236, "grid"),
        (542, 17, 230, "floors"),
        (560, 16, 242, "grid"),
    ]:
        tower(a, x, w, top, "city3", "city5", skin, 0.5)
    a.fill(
        "city4",
        rect(322, 217, 6, 5),
        rect(362, 213, 8, 5),
        rect(344, 226, 7, 4),
        rect(506, 223, 8, 5),
        rect(547, 225, 5, 5),
    )

    # Windows left on after dark, a different handful in each building.
    lit, crown = Art(), Art()
    lots = [
        (327, 11, 180),
        (342, 14, 152),
        (403, 13, 142),
        (421, 14, 136),
        (443, 33, 126),
        (484, 12, 162),
        (533, 13, 188),
        (549, 11, 208),
        (367, 28, 100),
        (297, 11, 170),
        (313, 9, 190),
        (502, 17, 232),
        (522, 18, 240),
        (543, 15, 234),
        (337, 19, 234),
        (320, 14, 226),
        (301, 16, 236),
        (464, 14, 190),
        (485, 14, 202),
        (442, 13, 208),
    ]
    for i in (0, 1):
        lit.fill(
            f"url(#bay-lit{i})",
            *(rect(x + 0.6, top, w - 1.2, 262 - top) for x, w, top in lots[i::2]),
        )
    crown.fill("sun2", "M371 88Q372 66 382 65T393 88z")
    a.raw(f'<g class="night">{lit}<g opacity=".8">{crown}</g></g>')
    telegraph_hill(a)
    waterfront(a)
    return str(a)


def lit_pattern(seed: int) -> str:
    """A patch of windows with some lights on, big enough not to look repeated."""
    rng = random.Random(seed)
    panes = "".join(
        f"M{num(0.8 + col * 3.6)} {num(1 + row * 5)}h2v2.2h-2z"
        for col in range(9)
        for row in range(13)
        if rng.random() < 0.32
    )
    return (
        f'<pattern id="bay-lit{seed}" width="32.4" height="65" patternUnits="userSpaceOnUse">'
        f'<path fill="var(--bay-win)" d="{panes}"/></pattern>'
    )


def telegraph_hill(a: Art) -> None:
    """Coit Tower above its trees, and houses climbing the slopes."""
    a.fill(
        "city1",
        (
            "M556 272L582 246 604 224 622 211Q640 201 658 211L676 228 694 247 716 262"
            " 728 272z"
        ),
    )
    a.fill("city3", ("M640 206Q650 205 658 211L676 228 694 247 716 262 728 272H650z"))
    # Coit Tower: fluted shaft, arcade on top.
    a.fill("cream", rect(634, 166, 12, 46))
    a.fill("tan", rect(641, 166, 5, 46))
    a.line("tan", 0.7, "M636.4 175V210M638.8 175V210")
    a.line("city3", 0.6, "M643.4 175V210")
    a.fill("cream", rect(632.6, 160, 14.8, 4), rect(633.4, 172.6, 13.2, 1.8))
    a.fill("tan", rect(641, 160, 6.4, 4))
    a.fill(
        "city5",
        *(f"M{num(x)} 171.6V167.4a1 1 0 0 1 2 0V171.6z" for x in (635, 638, 641, 644)),
    )
    # Eucalyptus and pine around its feet.
    a.fill(
        "city5",
        (
            "M598 236Q597 228 605 227 604 219 612 219 613 211 621 212 624 204 632 207 640 201 648 207"
            " 657 204 660 212 669 213 669 221 677 223 677 231L682 240H600z"
        ),
    )
    a.fill(
        "palm",
        (
            "M604 230Q606 222 612 223 614 215 621 216 625 208 632 211 638 206 643 211L630 217 618 224 610 231z"
        ),
    )
    rng = random.Random(7)
    # Houses in rows down to the piers.
    houses = ["cream", "tan", "blush", "cream", "sage", "tan"]
    for y, x0, x1 in [(238, 604, 676), (250, 586, 692), (262, 570, 706)]:
        x, row = float(x0), Art()
        shaded, roofs, tops, panes = [], [], [], []
        while x < x1:
            w = rng.uniform(8, 12)
            h = rng.uniform(10, 16)
            color = houses[rng.randrange(6)]
            top = y - h + 4
            row.fill(color, rect(x, top, w, h + 8))
            shaded.append(rect(x + w - 2.2, top, 2.2, h + 8))
            if rng.random() < 0.5:
                roofs.append(
                    poly((x - 0.6, top), (x + w / 2, top - 4), (x + w + 0.6, top))
                )
            else:
                tops.append(rect(x - 0.4, top - 1.2, w + 0.8, 1.6))
            panes += [
                rect(x + 1.4 + c * 3, top + 2.6 + r * 4.4, 1.6, 2.4)
                for c in range(int((w - 3) / 3) + 1)
                for r in range(2)
            ]
            x += w + (0.4 if rng.random() < 0.7 else 5)
        a.raw(str(row))
        a.fill("city3", *shaded)
        a.fill("rust", *roofs)
        a.fill("city4", *tops)
        a.fill("pane", *panes)


def waterfront(a: Art) -> None:
    """The Embarcadero: Ferry Building, pier sheds, palms and the F line."""
    a.fill("city5", "M284 273L288 262H704L712 273z")
    # Pier sheds either side, each with its arch.
    for x, w in [
        (290, 30),
        (326, 24),
        (486, 30),
        (522, 34),
        (562, 28),
        (598, 36),
        (642, 28),
        (674, 24),
    ]:
        a.fill(
            "cream",
            poly((x, 272), (x, 260), (x + w / 2, 256), (x + w, 260), (x + w, 272)),
        )
        a.fill(
            "rust",
            poly(
                (x - 1, 260.6),
                (x + w / 2, 256),
                (x + w + 1, 260.6),
                (x + w + 1, 259.2),
                (x + w / 2, 254.4),
                (x - 1, 259.2),
            ),
        )
        cx = x + w / 2
        a.fill(
            "pane",
            f"M{num(cx - 3.4)} 272V265.4a3.4 3.4 0 0 1 6.8 0V272z",
            *(
                rect(cx + s * k - 1.2, 264, 2.4, 3.4)
                for s in (-1, 1)
                for k in ((7, 11) if w > 26 else (7,))
            ),
        )
    # The Ferry Building.
    c = 418.0
    a.fill("cream", rect(c - 62, 254, 124, 18))
    a.fill(
        "rust", poly((c - 64, 254.6), (c - 59, 249.6), (c + 59, 249.6), (c + 64, 254.6))
    )
    a.fill("tan", rect(c - 62, 262, 124, 1.2))
    a.fill(
        "pane",
        *(
            f"M{num(c - 59.6 + i * 5)} 261V257.4a1.5 1.5 0 0 1 3 0V261z"
            for i in range(24)
            if abs(i - 11.4) > 2
        ),
        *(rect(c - 59.6 + i * 5, 265, 3, 7) for i in range(24) if abs(i - 11.4) > 2),
    )
    a.fill("cream", rect(c - 10, 246, 20, 26))
    a.fill("tan", rect(c + 6, 246, 4, 26))
    a.fill(
        "pane",
        *(f"M{num(c - 7.6 + i * 5.4)} 270V256.4a2 2 0 0 1 4 0V270z" for i in range(3)),
    )
    # Its clock tower, in four stages like the Giralda's.
    a.fill("cream", rect(c - 6, 204, 12, 44))
    a.fill("tan", rect(c + 2.4, 204, 3.6, 44))
    a.fill("rust", rect(c - 7.4, 202, 14.8, 2.4), rect(c - 7, 224, 14, 1.4))
    a.fill("cream", rect(c - 4.4, 192, 8.8, 10), rect(c - 3, 183, 6, 8))
    a.fill("tan", rect(c + 1.8, 192, 2.6, 10), rect(c + 1.2, 183, 1.8, 8))
    a.fill("rust", rect(c - 5.2, 190.6, 10.4, 1.8), rect(c - 3.8, 181.8, 7.6, 1.6))
    a.fill(
        "pane",
        *(rect(c - 3.4 + i * 2.6, 194, 1.5, 7) for i in range(3)),
        rect(c - 1.8, 185, 1.3, 5),
        rect(c + 0.6, 185, 1.3, 5),
        rect(c - 3.6, 229, 1.5, 12),
        rect(c - 0.7, 229, 1.5, 12),
        rect(c + 2.2, 229, 1.5, 12),
    )
    a.fill("cream", f"M{num(c - 2.6)} 181.8Q{num(c)} 174 {num(c + 2.6)} 181.8z")
    a.line("city5", 0.8, f"M{num(c)} 177V167")
    a.fill("gate", poly((c, 167), (c + 7, 169), (c, 171)))
    a.fill("city5", dot(c - 0.4, 214, 5))
    a.fill("face", dot(c - 0.4, 214, 4))
    a.line("city5", 0.8, f"M{num(c - 0.4)} 211V214l2.2 1.2")
    # Palms, and two historic streetcars going by.
    for x in (302, 338, 350, 480, 505, 540, 580, 624, 668):
        a.line("city5", 0.9, f"M{x} 272V261")
        a.line(
            "palm",
            1.3,
            (
                f"M{x - 4} 262Q{x - 2} 258 {x} 260.6 {x + 2} 258 {x + 4} 262"
                f"M{x - 3} 258.4L{x} 260.6 {x + 3} 258.4M{x} 257V260"
            ),
        )
    for x, body, roof in [(364, "#d9912b", "cream"), (448, "#2f7f6b", "cream")]:
        a.fill(body, f"M{x} 271V266.4q0-2.6 2.6-2.6h14.8q2.6 0 2.6 2.6V271z")
        a.fill(roof, f"M{x} 267.6V266q0-2.4 2.6-2.4h14.8q2.4 0 2.6 2.4v1.6z")
        a.fill("pane", *(rect(x + 1.6 + i * 2.9, 265.4, 2, 2.2) for i in range(6)))
        a.fill("city5", rect(x + 2.6, 270.6, 4, 1.6), rect(x + 13.4, 270.6, 4, 1.6))


def fog() -> str:
    """Karl, coming in through the Gate. Paper-colored, so hills sink into it."""
    a = Art()
    # Banks with rounded tops and thin, flat undersides.
    for x, y, puffs in [
        (664, 262, (9, 13, 11, 15, 10, 12, 8)),
        (700, 251, (6, 9, 12, 8, 6)),
        (742, 256, (7, 10, 13, 9)),
    ]:
        path, width = f"M{x} {y}", 0
        for size in puffs:
            path += f"a{num(size * 0.62)} {num(size * 0.5)} 0 0 1 {size} 0"
            width += size
        a.fill(
            "fog", path + f"l9 1.6-{width // 2 + 9} 1.8-{width - width // 2 + 12}-1.4z"
        )
    return str(a)


# ---------- The Bay Bridge ----------

# Feet along the western span: two suspension bridges, end to end.
TOWERS = (1160, 3470, 5790, 8100)
ANCHOR = 4630
SPAN_END = 9260


def scale(s: float) -> float:
    return 1 / (1 + 1.705e-4 * s)


def bridge_x(s: float) -> float:
    return 510 - 496 * scale(s)


def bridge_y(s: float, height: float) -> float:
    """Screen y of something `height` up the bridge (1 is the top of a tower)."""
    return 262 + (26 - 218 * height) * scale(s)


ROAD = 0.37


def cable_height(s: float) -> float:
    """The main cable, as a share of tower height."""
    for a, b in ((TOWERS[0], TOWERS[1]), (TOWERS[2], TOWERS[3])):
        if a <= s <= b:
            t = (s - (a + b) / 2) / ((b - a) / 2)
            return ROAD + 0.05 + (0.95 - ROAD) * t * t
    ends = {TOWERS[0]: 0, TOWERS[1]: ANCHOR, TOWERS[2]: ANCHOR, TOWERS[3]: SPAN_END}
    top = min(
        TOWERS,
        key=lambda t: (
            abs(t - s) + (0 if min(t, ends[t]) <= s <= max(t, ends[t]) else 1e6)
        ),
    )
    t = abs(s - ends[top]) / abs(top - ends[top])
    return ROAD + 0.03 + (0.97 - ROAD) * t**1.35


def yerba_buena(a: Art) -> None:
    """The island the bridge comes out of."""
    a.fill(
        "hill2",
        "M0 274L3 252 8 226 18 206 30 197 42 196 54 206 66 224 82 246 104 262 126 274z",
    )
    a.fill("city3", "M42 196L54 206 66 224 82 246 104 262 126 274H66L56 246 50 220z")
    a.fill(
        "city5",
        (
            "M6 230Q6 222 12 221 11 212 19 211 19 201 28 201 32 191 40 195 48 191 51 201"
            " 59 203 58 211 66 214 65 222L60 230 50 217 40 211 28 214 16 222z"
        ),
    )
    a.fill("city3", "M12 226Q12 217 20 217 22 207 31 208 36 201 42 208L30 216 20 224z")


def island_front(a: Art) -> None:
    """The near side of the island, over the end of the bridge."""
    a.fill(
        "hill2",
        "M0 274L3 252 8 226 16 210 30 203 43 206 49 226 54 244 66 260 84 268 90 274z",
    )
    a.fill("city3", "M43 206L49 226 54 244 66 260 84 268 90 274H60L46 250 38 226z")
    a.fill(
        "city5",
        (
            "M7 228Q6 219 13 218 12 208 21 208 21 198 30 200 34 192 41 197 48 196 49 204"
            " 55 206 52 214 56 219 51 226L45 219 34 215 24 218 14 230z"
            "M0 274L4 258Q10 248 18 254 22 244 30 251 38 246 43 256 52 254 57 263 68 262"
            " 74 269L92 274z"
        ),
    )
    a.fill("palm", "M13 220Q14 211 22 211 23 202 31 203 36 196 42 200L32 209 22 216z")


def bridge() -> str:
    a = Art()
    yerba_buena(a)
    steps = [i * 145 for i in range(int(SPAN_END / 145) + 1)]
    # Hangers.
    hangers = [
        f"M{num(bridge_x(s))} {num(bridge_y(s, ROAD))}V{num(bridge_y(s, cable_height(s)))}"
        for s in steps
    ]
    a.line("cable", 0.6, *hangers)
    points = sorted({*steps, *TOWERS, ANCHOR, SPAN_END})
    line = "M" + "L".join(
        f"{num(bridge_x(s))} {num(bridge_y(s, cable_height(s)))}" for s in points
    )
    a.line("bridge", 2, line)
    # Two decks with the stiffening truss between them.
    ends = (60, SPAN_END + 200)
    top, low = ROAD, ROAD - 0.055
    a.line(
        "bridge",
        0.8,
        "M"
        + "L".join(
            f"{num(bridge_x(s))} {num(bridge_y(s, top if i % 2 else low))}"
            for i, s in enumerate(range(ends[0], ends[1], 110))
        ),
    )
    for h, thick in ((top, 0.016), (low, 0.02)):
        a.fill(
            "deck",
            poly(
                (bridge_x(ends[0]), bridge_y(ends[0], h)),
                (bridge_x(ends[1]), bridge_y(ends[1], h)),
                (bridge_x(ends[1]), bridge_y(ends[1], h - thick)),
                (bridge_x(ends[0]), bridge_y(ends[0], h - thick)),
            ),
        )
    island_front(a)
    # The anchorage between the two bridges, a concrete block out in the water.
    ax, k = bridge_x(ANCHOR), scale(ANCHOR)
    foot, head = bridge_y(ANCHOR, -0.01), bridge_y(ANCHOR, ROAD + 0.06)
    a.fill(
        "bridge",
        poly(
            (ax - 15 * k, foot),
            (ax - 12 * k, head),
            (ax + 13 * k, head),
            (ax + 17 * k, foot),
        ),
    )
    a.fill(
        "deck2",
        poly(
            (ax - 15 * k, foot),
            (ax - 12 * k, head),
            (ax - 1 * k, head),
            (ax - 1 * k, foot),
        ),
    )
    # Towers: two legs and stacked X bracing.
    for s in TOWERS:
        x, k = bridge_x(s), scale(s)
        y = lambda h, s=s: bridge_y(s, h)  # noqa: E731
        half = lambda h, k=k: (15 - 4.5 * h) * k  # noqa: E731
        levels = [0.02, 0.31, 0.40, 0.56, 0.71, 0.85, 0.98]
        a.line(
            "bridge",
            1.9 * k,
            *(
                f"M{num(x - half(p))} {num(y(p))}L{num(x + half(q))} {num(y(q))}"
                f"M{num(x + half(p))} {num(y(p))}L{num(x - half(q))} {num(y(q))}"
                for p, q in zip(levels, levels[1:], strict=False)
                if p != 0.31
            ),
        )
        a.line(
            "bridge",
            2.6 * k,
            *(
                f"M{num(x - half(h))} {num(y(h))}H{num(x + half(h))}"
                for h in levels[1:]
            ),
        )
        w = 2.3 * k
        for side in (-1, 1):
            foot_x, top_x = x + side * half(0), x + side * half(1)
            a.fill(
                "bridge",
                poly(
                    (foot_x - w, y(0)),
                    (top_x - w * 0.8, y(1.015)),
                    (top_x + w * 0.8, y(1.015)),
                    (foot_x + w, y(0)),
                ),
            )
            a.fill(
                "deck2",
                poly(
                    (foot_x - w, y(0)),
                    (top_x - w * 0.8, y(1.015)),
                    (top_x - w * 0.1, y(1.015)),
                    (foot_x - w * 0.2, y(0)),
                ),
            )
        a.fill("deck", rect(x - 21 * k, y(0.03), 42 * k, 7.6 * k))
        a.fill("deck2", rect(x - 21 * k, y(0.03), 42 * k, 1.8 * k))
    a.fill(
        "foam",
        *(
            shard(
                bridge_x(s) - 27 * scale(s),
                bridge_y(s, -0.012),
                54 * scale(s),
                2.2 * scale(s),
            )
            for s in (*TOWERS, ANCHOR)
        ),
    )
    # After dark: the Bay Lights on the hangers, lamps on the deck, red beacons.
    glow = Art()
    for i, dashes in enumerate(("2 9", "2 4 2 11", "2 6"), 1):
        glow.raw(f'<g class="bay-lights-{i}">')
        glow.line(
            "star",
            1.2,
            *hangers[i % 3 :: 3],
            *hangers[(i + 1) % 3 :: 6],
            extra=f'stroke-dasharray="{dashes}"',
        )
        glow.raw("</g>")
    glow.line(
        "sun2",
        2,
        *(
            f"M{num(bridge_x(s))} {num(bridge_y(s, ROAD + 0.012))}h0"
            for s in range(100, SPAN_END, 290)
        ),
        extra='stroke-linecap="round"',
    )
    glow.fill("gate", *(dot(bridge_x(s), bridge_y(s, 1.03), 1.8) for s in TOWERS))
    a.raw(night(glow))
    return str(a)


# ---------- Water ----------


def water() -> str:
    a = Art()
    rng = random.Random(21)

    def bands(
        color: str,
        y0: float,
        y1: float,
        step: float,
        h: float,
        left: Point,
        right: Point,
    ) -> None:
        shapes = []
        y = y0
        while y < y1:
            x0, x1 = rng.uniform(*left), rng.uniform(*right)
            shapes.append(
                poly(
                    (round(x0), y),
                    (round(x0 + rng.uniform(60, 130)), y - h / 2),
                    (round(x1 - rng.uniform(60, 130)), y - h / 2),
                    (round(x1), y),
                    (round(x1 - rng.uniform(50, 150)), y + h / 2),
                    (round(x0 + rng.uniform(50, 150)), y + h / 2),
                )
            )
            y += step
        a.fill(color, *shapes)

    def chop(
        color: str,
        y0: float,
        y1: float,
        count: int,
        w: Point,
        h: Point,
        xs: Point = (20, 780),
    ) -> None:
        for _ in range(count):
            t = rng.random()
            length = rng.uniform(*w) * (0.5 + t)
            x = rng.uniform(xs[0], xs[1] - length)
            a.fill(
                color,
                shard(
                    x,
                    y0 + (y1 - y0) * t,
                    length,
                    rng.uniform(*h),
                    rng.uniform(0.3, 0.7),
                ),
            )

    a.fill("water1", "M4 272L799 271 776 278 792 284 40 286 12 279 24 276z")
    bands("water1", 280, 322, 6, 10, (0, 34), (766, 799))
    bands("water2", 312, 372, 7, 12, (0, 40), (758, 799))
    bands("water3", 362, 414, 7, 12, (4, 50), (746, 796))
    # Raggeder and shorter toward the bottom, so the scene has no edge.
    bands("water3", 417, 422, 6, 9, (40, 110), (690, 760))
    chop("water3", 422, 436, 26, (150, 300), (2.4, 5), (70, 730))
    # The city and the bridge, dark on the near-shore water.
    chop("water2", 276, 312, 46, (30, 110), (1.4, 3))
    chop("city3", 273.5, 284, 26, (24, 80), (1.4, 2.6), (280, 730))
    chop("water1", 314, 352, 26, (50, 140), (1.4, 3.4))
    chop("water3", 326, 372, 24, (70, 190), (2, 4.4))
    chop("water2", 380, 420, 22, (60, 150), (1.6, 4))
    chop("water1", 400, 430, 9, (40, 110), (1.2, 2.4), (130, 660))
    # Paper showing through at the edges, like a worn print.
    a.fill(
        "paper",
        shard(0, 301, 70, 3),
        shard(742, 312, 58, 3),
        shard(0, 345, 76, 4),
        shard(728, 341, 72, 3),
        shard(150, 421, 150, 2.4),
        shard(520, 424, 120, 2.6),
        shard(330, 429, 130, 2.4),
    )
    return str(a)


def glint() -> str:
    """The sun's path on the water: slivers that widen as they come closer."""
    a = Art()
    rng = random.Random(9)
    y = 275.0
    while y < 362:
        t = (y - 275) / 87
        for _ in range(2):
            w = rng.uniform(30, 74) * (1 + 0.5 * t)
            x = 452 + rng.uniform(-46, 46) * (0.7 + 0.6 * t) - w / 2
            a.fill(
                "glint" if rng.random() < 0.7 else "sun3",
                shard(
                    x, y + rng.uniform(-1, 1), w, 1.6 + 1.6 * t, rng.uniform(0.3, 0.7)
                ),
            )
        y += 3.6 + 1.6 * t
    return str(a)


# ---------- Ferries ----------


def person(x: float, y: float, coat: str) -> str:
    return (
        f'<path fill="{coat}" d="M{num(x - 1.5)} {num(y)}v-4.6q0-1.6 1.5-1.6t1.5 1.6v4.6z"/>'
        f'<circle fill="var(--bay-skin)" cx="{num(x)}" cy="{num(y - 7.4)}" r="1.2"/>'
    )


def ferry() -> str:
    """A passenger catamaran, bow to the left, floating at y = 0."""
    a = Art()
    # The far hull, seen past the near one, and the shadow between them.
    a.fill("navy", "M-9-23L22-23 30 3H16Q1-5-9-23z")
    a.fill("deck", "M4-23H8L30 3H24z")
    # Near hull.
    a.fill("white", "M4-25H250V-7H14z")
    a.fill("navy", "M11.5-9Q18 1 34 4H244L250-3V-9z")
    a.fill("red", "M6.4-17.6H250V-9H11.8z")
    a.fill("white", "M60-9L74-17.6H80L66-9zM84-9L98-17.6H101L87-9z")
    # Bow rail and bulwark.
    a.fill("white", "M-9-23L-5-30H42V-23z")
    a.fill("shade", rect(-6, -24.4, 256, 1.6))
    a.line("navy", 0.9, "M-3-30V-38H34M5-38V-30M13-38V-30M21-38V-30M-3-34H34")
    # Main cabin.
    a.fill("white", "M28-25L44-52H240V-25z")
    a.fill("pane2", "M38.4-29L49.4-47.6H57V-29z")
    a.fill("glass2", "M43-37L49.4-47.6H53L45-34z")
    panes = [62 + i * 14.4 for i in range(11)]
    a.fill("pane2", *(rect(x, -47, 12, 15) for x in panes))
    a.fill("glass2", *(poly((x + 1, -46), (x + 7, -46), (x + 1, -37)) for x in panes))
    a.fill("shade", rect(222, -49, 12, 24))
    a.fill("navy", rect(223.6, -47, 8.8, 22))
    # Upper deck, set back, open at the stern.
    a.fill("red", "M36-55.6H248V-51.6H33.6z")
    a.fill("white", "M62-55.6L74-75H176V-55.6z")
    a.fill(
        "pane2",
        "M69.4-58.6L77.4-71.6H84V-58.6z",
        *(rect(88 + i * 14.4, -71.6, 12, 11.6) for i in range(6)),
    )
    a.fill(
        "glass2",
        *(
            poly((89 + i * 14.4, -70.6), (95 + i * 14.4, -70.6), (89 + i * 14.4, -64))
            for i in range(6)
        ),
    )
    a.raw(
        "".join(
            person(x, -55.6, c)
            for x, c in [
                (184, "#f0a73a"),
                (196, "#2b7f86"),
                (201, "#d9482b"),
                (214, "#f3e3bd"),
                (228, "#9b4f8c"),
                (233, "#1d5663"),
            ]
        )
    )
    a.line(
        "navy",
        0.9,
        "M178-63H246V-55.6M178-59.4H246"
        + "".join(f"M{x}-63V-55.6" for x in range(186, 246, 10)),
    )
    # Roof, life rafts, wheelhouse, exhausts, mast.
    a.fill("red", "M66-78.4H186V-74.6H64z")
    a.fill("white", *(f"M{x}-78.4v-3.4q0-2 2-2h7q2 0 2 2v3.4z" for x in (132, 146)))
    a.line("shade", 0.8, "M137.5-84V-78.4M151.5-84V-78.4")
    a.fill("white", "M74-78.4L84-95H118V-78.4z")
    a.fill(
        "pane2", "M79.6-82L86-92.4H93V-82zM95-92.4H104V-82H95zM106-92.4H115V-82H106z"
    )
    a.fill("glass2", "M82.6-85L86-91.4H89L84-83zM96-91.4H100L96-86z")
    a.fill("red", "M80-98H122V-94.6H78z")
    a.fill("red", "M162-78.4L166-93H178V-78.4z")
    a.fill("navy", "M165.4-91L166.4-96H179V-91z")
    a.line("navy", 1.4, "M106-98V-128M99-112H113M101-119H111")
    a.line("navy", 2.2, "M100-106H112")
    a.fill("navy", dot(97, -101, 2.6))
    a.fill("gate", "M106.6-128L119-125 106.6-121.6z")
    a.line("navy", 1, "M247-55.6V-76")
    a.fill("gate", "M246.4-76L233-74 235-71.6 233-69 246.4-67z")
    # Life rings.
    for x in (208, 216):
        a.line("gate", 1.5, f"M{x - 2.2}-39a2.2 2.2 0 1 0 4.4 0 2.2 2.2 0 1 0-4.4 0z")
    lamps = Art()
    lamps.fill("red", dot(82, -99, 1.4))
    lamps.fill("star", dot(106, -129, 1.6))
    a.raw(night(lamps))
    return str(a)


def small_ferry(a: Art, x: float, y: float, s: float, stripe: str) -> None:
    """A ferry far off, bow to the right."""
    a.raw(
        f'<g transform="translate({num(x)} {num(y)}) scale({num(s)})">'
        '<path fill="var(--bay-navy)" d="M0-5H60L54 3H3z"/>'
        '<path fill="var(--bay-white)" d="M0-10H63L60-4H0zM5-17H48L54-10H5zM12-23H38L43-17H12zM28-28h9l3 5H28z"/>'
        f'<path fill="{stripe}" d="M0-7H61.6L60-4H0zM10-24.4H39v1.8H10z"/>'
        '<path fill="var(--bay-pane2)" d="M8-15.4H46l2.6 3.8H8zM15-21.6H36l2.6 3H15zM31-27h5l2 3h-7z"/>'
        '<path fill="none" stroke="var(--bay-navy)" d="M24-24V-34M20-31h8"/>'
        '<path fill="var(--bay-paper)" d="M-34 2L0 .6 58 3 40 5-4 4.4z"/></g>'
    )


def wake() -> str:
    a = Art()
    a.fill(
        "foam",
        "M-26 6L4 2.6Q12-2 17 2L60 4.6 130 3 236 4 254-1 266 2 306 1.4 284 5 312 7.4 236 9 176 7.6"
        " 110 9.6 52 7.4 6 9z",
    )
    a.fill("water2", shard(60, 6.4, 90, 1.4), shard(170, 6, 70, 1.2))
    return str(a)


# ---------- The parade on the viaduct ----------

TIRE = "navy"


def wheels(a: Art, *xs: float, r: float = 3.8) -> None:
    a.fill(TIRE, *(dot(x, -r, r) for x in xs))
    a.fill("shade", *(dot(x, -r, r * 0.42) for x in xs))


def bus_shell() -> tuple[str, str]:
    """A city bus facing right: what goes under the livery, and over it."""
    under, over = Art(), Art()
    under.fill("deck2", "M10-24.4l2-2.8h18l2 2.8zM46-24.4l1.4-2h14l1.4 2z")
    under.fill(
        "white", "M1-3.4V-21.4Q1-24.6 4.4-24.6H79Q82.6-24.6 83.6-21L85.4-11V-3.4z"
    )
    over.fill("pane2", "M3.4-21.4H70.6V-11.6H3.4zM76.4-21.4H81.6L83.8-11H76.4z")
    over.fill(
        "glass2",
        *(
            poly((x, -21), (x + 4.4, -21), (x, -14))
            for x in (4.4, 14.8, 25.2, 35.6, 56.4)
        ),
    )
    over.line(
        "white",
        0.8,
        "M14-21.4V-11.6M24.4-21.4V-11.6M34.8-21.4V-11.6M56-21.4V-11.6M66-21.4V-11.6",
    )
    # Two doors, a lit sign, lamps.
    over.fill("shade", rect(44, -21.8, 10, 18), rect(70, -21.8, 6.6, 18))
    over.fill(
        "pane2",
        rect(44.8, -20.8, 3.8, 15.6),
        rect(49.4, -20.8, 3.8, 15.6),
        rect(70.8, -20.8, 5, 15.6),
    )
    over.fill("sun1", rect(56.8, -23.8, 12, 1.6), rect(83, -7.6, 2, 1.8))
    over.fill("red", rect(1, -9, 1, 2.6))
    over.fill("navy", *(f"M{x - 4.8}-3.4a4.8 4.8 0 0 1 9.6 0z" for x in (17, 64)))
    wheels(over, 17, 64, r=3.6)
    return str(under), str(over)


BUS_LIVERIES = [
    # A skirt, a swoop up the back, a belt under the windows, a wave.
    "M1-10.4H85.5V-3.4H1z",
    "M1-24.6H26Q38-14 58-3.4H1zM30-24.6H34Q48-12 66-3.4H61Q44-13 30-24.6z",
    "M1-11H85.4L85.5-8.4H1zM1-6.8H85.4V-5.2H1zM1-24.6H9V-3.4H1z",
    "M1-7Q20-13 42-8T85.4-8.6V-3.4H1zM1-24.6H79Q82-24.6 83-23H1z",
]


def bart() -> tuple[str, float]:
    a = Art()
    for i, x in enumerate((0, 121)):
        end = x + 118
        if i:
            a.fill(
                "silver",
                f"M{x}-4V-25.6H{end - 11}Q{end - 5}-25.6 {end - 3}-20L{end}-9V-4z",
            )
            a.fill(
                "navy",
                f"M{end - 14}-25.6H{end - 11}Q{end - 5}-25.6 {end - 3}-20L{end}-9V-6.6H{end - 5}L{end - 11}-14z",
            )
            a.fill(
                "glass2",
                f"M{end - 10}-23.4H{end - 8}Q{end - 6}-22 {end - 4.4}-14H{end - 8}z",
            )
            a.fill("sun1", rect(end - 3, -8.6, 2.6, 1.6))
        else:
            a.fill("silver", rect(x, -25.6, 118, 21.6))
        length = 104 if i else 118
        a.fill("#1f86c0", rect(x, -9.4, length, 3), rect(x, -25.6, length - 1, 1.5))
        a.fill("shade", rect(x, -6.4, 118 - 4 * i, 2.4))
        # Three doors a side, windows between.
        doors = (18, 53, 88)
        a.fill(
            "pane2",
            *(rect(x + dx, -21, w, 9.6) for dx, w in ((3, 13), (32, 19), (67, 19))),
        )
        if not i:
            a.fill("pane2", rect(x + 102, -21, 13, 9.6))
        a.fill(
            "glass2",
            *(
                poly((x + dx, -20.6), (x + dx + 6, -20.6), (x + dx, -13))
                for dx in (3.6, 32.6, 67.6)
            ),
        )
        a.fill("shade", *(rect(x + d, -22.6, 12, 16.4) for d in doors))
        a.fill(
            "pane2",
            *(rect(x + d + o, -21, 3.8, 9.6) for d in doors for o in (1.4, 6.8)),
        )
        a.fill("navy", rect(x + 8, -4, 24, 2.4), rect(x + 84, -4, 24, 2.4))
        wheels(a, x + 13, x + 27, x + 89, x + 103, r=2.5)
    a.fill("navy", rect(117, -22, 5, 17))
    return str(a), 239


def caltrain() -> tuple[str, float]:
    """The double-deck electrics: white sides, red ends, windows in two rows."""
    a = Art()
    for i, x in enumerate((0, 127)):
        end = x + 124
        if i:
            a.fill(
                "white", f"M{x}-4V-33H{end - 16}Q{end - 8}-33 {end - 4}-22L{end}-10V-4z"
            )
            a.fill(
                "#cf2030",
                f"M{end - 30}-33H{end - 16}Q{end - 8}-33 {end - 4}-22L{end}-10V-4H{end - 44}Q{end - 32}-16 {end - 30}-33z",
            )
            a.fill(
                "navy",
                f"M{end - 15}-30H{end - 13}Q{end - 8}-28 {end - 5.4}-19H{end - 15}z",
            )
            a.fill("glass2", f"M{end - 14}-29H{end - 12}L{end - 10.4}-21H{end - 14}z")
            a.fill("sun1", rect(end - 4.6, -11, 3, 1.8))
        else:
            a.fill("white", rect(x, -33, 124, 29))
            a.fill("#cf2030", f"M{x}-33H{x + 10}Q{x + 12}-16 {x + 24}-4H{x}z")
        a.fill("steel", rect(x + (24 if not i else 0), -6.6, 100 if not i else 81, 2.6))
        n0, n1 = (14, 120) if not i else (4, 90)
        a.fill(
            "pane2",
            rect(x + n0, -30, n1 - n0, 8),
            rect(x + n0 + 10, -17, n1 - n0 - 24, 8),
        )
        a.line(
            "steel",
            0.8,
            *(
                f"M{num(x + n0 + 10.6 * j)}-30v8"
                for j in range(1, int((n1 - n0) / 10.6) + 1)
            ),
            *(
                f"M{num(x + n0 + 10 + 10.6 * j)}-17v8"
                for j in range(1, int((n1 - n0 - 24) / 10.6) + 1)
            ),
        )
        a.fill(
            "glass2",
            *(
                poly(
                    (x + n0 + 1 + 21.2 * j, -29.4),
                    (x + n0 + 7 + 21.2 * j, -29.4),
                    (x + n0 + 1 + 21.2 * j, -24),
                )
                for j in range(4)
            ),
        )
        door = x + n1 - 13
        a.fill("#cf2030", rect(door, -20, 11, 15))
        a.fill("pane2", rect(door + 1.4, -18.4, 3.6, 9), rect(door + 6, -18.4, 3.6, 9))
        a.fill("navy", rect(x + 8, -4, 24, 2.4), rect(x + 88, -4, 24, 2.4))
        wheels(a, x + 13, x + 27, x + 93, x + 107, r=2.6)
    a.fill("navy", rect(123, -28, 5, 23))
    a.line("navy", 1, "M58-33l7-6-6-5M54-44h11")
    return str(a), 251


def smart() -> tuple[str, float]:
    a = Art()
    for i, x in enumerate((0, 115)):
        end = x + 112
        if i:
            a.fill("silver", f"M{x}-4V-27H{end - 9}L{end - 2}-17 {end}-8V-4z")
            a.fill(
                "#5f9d3a",
                f"M{end - 22}-27H{end - 9}L{end - 2}-17 {end}-8V-4H{end - 40}Q{end - 26}-12 {end - 22}-27z",
            )
            a.fill("navy", f"M{end - 11}-24.6H{end - 9.4}L{end - 3.6}-16.4H{end - 11}z")
            a.fill("sun1", rect(end - 4, -9.4, 3, 1.8))
        else:
            a.fill("silver", f"M{x}-4V-8L{x + 2}-17 {x + 9}-27H{end}V-4z")
            a.fill(
                "#5f9d3a",
                f"M{x}-4V-8L{x + 2}-17 {x + 9}-27H{x + 22}Q{x + 26}-12 {x + 40}-4z",
            )
            a.fill("navy", f"M{x + 11}-24.6H{x + 9.4}L{x + 3.6}-16.4H{x + 11}z")
        x0, x1 = (x + 28, x + 108) if not i else (x + 4, x + 84)
        a.fill("steel", rect(x0 - 4, -23.4, x1 - x0 + 8, 12.4))
        a.fill("#5f9d3a", rect(x0 + 6, -8.6, x1 - x0, 1.8))
        a.fill("pane2", *(rect(x0 + 13.4 * j, -21.8, 11.4, 9) for j in range(6)))
        a.fill(
            "glass2",
            *(
                poly(
                    (x0 + 0.8 + 13.4 * j, -21.2),
                    (x0 + 6.4 + 13.4 * j, -21.2),
                    (x0 + 0.8 + 13.4 * j, -15),
                )
                for j in range(6)
            ),
        )
        a.fill("steel", rect(x + 34, -27.8 - 1.6, 34, 2.4))
        a.fill("navy", rect(x + 10, -4, 22, 2.4), rect(x + 80, -4, 22, 2.4))
        wheels(a, x + 15, x + 27, x + 85, x + 97, r=2.6)
    a.fill("navy", rect(111, -23, 5, 18))
    return str(a), 227


def light_rail(
    body: str, stripe: str, second: str, joints: tuple[int, ...], length: int
) -> tuple[str, float]:
    a = Art()
    a.fill(
        body,
        f"M0-3V-9L3-20Q4.6-25 10-25H{length - 10}Q{length - 4.6}-25 {length - 3}-20L{length}-9V-3z",
    )
    a.fill(
        "pane2",
        f"M4.4-12L6.6-19.4Q7.6-22 11-22H{length - 11}Q{length - 7.6}-22 {length - 6.6}-19.4L{length - 4.4}-12z",
    )
    a.fill(stripe, f"M.6-10.4L1.2-12.6H{length - 1.2}L{length - 0.6}-10.4z")
    a.fill(second, f"M0-5.4H{length}V-3H0z")
    a.line(body, 1, *(f"M{x}-22V-12" for x in range(20, length - 14, 13)))
    a.fill(
        "glass2",
        *(
            poly((x, -21.4), (x + 5, -21.4), (x, -14.6))
            for x in range(21, length - 20, 26)
        ),
    )
    doors = [x + d for x, d in zip((0, *joints), (16, 14, 14), strict=False)] + [
        length - 28
    ]
    a.fill("shade", *(rect(d, -22.4, 11, 19) for d in doors))
    a.fill("pane2", *(rect(d + o, -21, 4, 14.4) for d in doors for o in (1, 6)))
    a.fill("navy", *(rect(j - 2, -24, 4, 20) for j in joints))
    a.line("steel", 0.6, *(f"M{j}-24V-4" for j in joints))
    a.fill("sun1", rect(length - 2.6, -8.4, 2.4, 1.8), rect(length - 21, -24.4, 9, 1.6))
    a.fill("steel", rect(20, -27, 22, 2.2), rect(length - 48, -27, 20, 2.2))
    mid = length // 2 + 6
    a.line("navy", 1, f"M{mid}-25l8-5-7-5M{mid - 4}-35.4h12")
    spots = [
        11,
        23,
        *(o for j in joints for o in (j - 5, j + 5)),
        length - 23,
        length - 11,
    ]
    wheels(a, *spots, r=2.6)
    return str(a), length


RAIL = {
    "BART": bart(),
    "Caltrain": caltrain(),
    "SMART": smart(),
    "Muni Metro": light_rail("silver", "#c8202f", "#c8202f", (68,), 136),
    "VTA": light_rail("white", "#e0a526", "#29588c", (52, 92), 144),
}
# A turn for everyone: each train, then buses between them, one per agency.
PARADE = [
    "AC Transit",
    "Marin Transit",
    "BART",
    "SamTrans",
    "SolTrans",
    "County Connection",
    "Caltrain",
    "Golden Gate Transit",
    "Tri Delta Transit",
    "Union City Transit",
    "Wheels",
    "Muni Metro",
    "WestCAT",
    "VINE",
    "Santa Rosa CityBus",
    "SMART",
    "Dumbarton Express",
    "Petaluma Transit",
    "FAST",
    "Muni Bus",
    "VTA",
    "Sonoma County Transit",
    "Vacaville City Coach",
]


def parade() -> tuple[str, float]:
    """Everyone in a line, facing right. Returns the markup and its length."""
    rng = random.Random(5)
    x, out, buses = 0.0, [], 0
    colors = config.transit_categories.color_map
    for name in PARADE:
        if name in RAIL:
            body, length = RAIL[name]
            out.append(f'<g transform="translate({num(x)} 0)">{body}</g>')
        else:
            length = 86
            out.append(
                f'<g transform="translate({num(x)} 0)" fill="{colors[name].lower()}">'
                '<use href="#bay-bus-a"/>'
                f'<path d="{BUS_LIVERIES[buses % len(BUS_LIVERIES)]}"/>'
                '<use href="#bay-bus-b"/></g>'
            )
            buses += 1
        x += length + rng.choice([26, 38, 54])
    return "".join(out), round(x)


def viaduct() -> str:
    a = Art()
    # Piers, with their reflections broken up by the chop.
    for x in range(88, 740, 88):
        a.fill(
            "stone",
            poly(
                (x - 13, DECK + 10),
                (x + 13, DECK + 10),
                (x + 6, DECK + 17),
                (x + 5, 431),
                (x - 5, 431),
                (x - 6, DECK + 17),
            ),
        )
        a.fill(
            "stone2",
            poly(
                (x + 1, DECK + 10),
                (x + 13, DECK + 10),
                (x + 6, DECK + 17),
                (x + 5, 431),
                (x + 1, 431),
            ),
        )
        a.fill(
            "stone2",
            shard(x - 9, 434, 20, 2),
            shard(x - 6, 438, 15, 1.6),
            shard(x - 7, 442, 11, 1.2),
        )
        a.fill("foam", shard(x - 12, 431, 26, 1.8))
    a.fill("stone", rect(20, DECK, 760, 10))
    a.fill("stone2", rect(20, DECK + 6.6, 760, 3.6))
    a.line("stone2", 0.7, *(f"M{x} {num(DECK)}v6.6" for x in range(44, 760, 22)))
    a.fill("deck", rect(20, DECK - 0.6, 760, 1.6))
    return str(a)


# ---------- The two near shores ----------


def cypress(a: Art, x: float, y: float, s: float, lean: float) -> None:
    """A Monterey cypress, combed sideways by the wind."""

    def p(px: float, py: float) -> str:
        return f"{num(x + (px + lean * -py * 0.25) * s)} {num(y + py * s)}"

    a.line("bark", 2.6 * s, f"M{p(0, 2)}Q{p(-1, -16)} {p(1, -34)}")
    a.line(
        "bark",
        1.6 * s,
        f"M{p(-0.5, -16)}Q{p(8, -22)} {p(14, -30)}M{p(0, -22)}Q{p(-7, -26)} {p(-12, -34)}",
    )
    pads = [
        (-15, -33, 13, 5),
        (15, -30, 13, 4.6),
        (0, -40, 19, 6.4),
        (8, -48, 14, 5),
        (-5, -53, 9, 3.8),
    ]
    for color, dy, grow in (("leaf2", 0, 1.0), ("leaf", -1.8, 0.8)):
        a.fill(
            color,
            *(
                f"M{p(cx - w * grow, cy + dy + h * 0.5)}Q{p(cx - w * grow * 0.9, cy + dy - h)} {p(cx - w * 0.1, cy + dy - h)}"
                f"T{p(cx + w * grow, cy + dy + h * 0.2)}Q{p(cx + w * 0.4, cy + dy + h * 0.9)} {p(cx - w * grow, cy + dy + h * 0.5)}z"
                for cx, cy, w, h in pads
            ),
        )


def poppies(a: Art, spots: list[Point]) -> None:
    a.line("leaf", 0.8, *(f"M{num(x)} {num(y)}v5" for x, y in spots))
    a.fill(
        "poppy",
        *(
            f"M{num(x - 2.8)} {num(y - 2.6)}q1.4-1.2 2.8 .4 1.4-1.6 2.8-.4 0 4-2.8 4t-2.8-4z"
            for x, y in spots
        ),
    )


def shores() -> str:
    a = Art()
    # Left: a rocky point with two cypresses, hiding the end of the line.
    cypress(a, 44, 362, 1.2, 0.5)
    a.fill(
        "rock2",
        (
            "M0 440L10 424 8 402 16 378 26 361 40 352 60 350 76 355 86 367 92 388 106 406"
            " 114 426 140 437 100 443 44 447z"
        ),
    )
    a.fill(
        "rock",
        "M0 440L10 424 8 402 16 378 26 361 40 352 48 351 40 368 44 384 28 402 32 422 14 436z",
    )
    a.fill(
        "rock3",
        (
            "M60 350L76 355 86 367 92 388 106 406 114 426 140 437 108 440 90 420 76 404 72 382 62 368z"
        ),
    )
    a.fill(
        "gold2",
        "M12 376L18 359 34 350 58 347 78 353 90 370 78 364 68 369 56 362 44 368 32 364 22 371z",
    )
    a.fill("gold", "M18 362L34 350 58 347 74 351.6 62 356 50 353 38 359 26 359z")
    cypress(a, 68, 354, 0.82, 0.5)
    poppies(
        a,
        [
            (15, 358),
            (21, 354),
            (26, 350),
            (32, 347),
            (56, 344),
            (75, 349),
            (80, 353),
            (85, 359),
        ],
    )
    # Right: a bluff, with someone who biked out to watch.
    a.fill(
        "rock2",
        (
            "M662 439L690 428 696 408 708 392 712 372 724 356 744 350 768 351 784 361 792 380"
            " 790 404 798 424 800 438 760 445z"
        ),
    )
    a.fill(
        "rock",
        (
            "M662 439L690 428 696 408 708 392 712 372 724 356 738 352 730 372 734 390 718 404"
            " 722 424 702 438z"
        ),
    )
    a.fill(
        "rock3",
        "M768 351L784 361 792 380 790 404 798 424 800 438 772 442 780 416 768 398 774 374z",
    )
    a.fill(
        "gold2",
        "M712 371L724 355 744 348.6 770 350 788 362 793 374 780 366 768 371 756 363 742 369 728 363z",
    )
    a.fill("gold", "M722 358L744 348.6 770 350 782 357 766 358 754 354 738 360z")
    poppies(a, [(715, 361), (720, 355), (726, 350), (731, 348), (783, 356), (788, 361)])
    # The bike, on its stand, and its rider.
    a.line(
        "dark",
        1.1,
        *(
            f"M{x - 4.6} 346a4.6 4.6 0 1 0 9.2 0 4.6 4.6 0 1 0-9.2 0z"
            for x in (757, 774)
        ),
    )
    a.line(
        "bike",
        1.7,
        "M757 346L762 337.6H770L774 346M762 337.6L765.4 346H757M765.4 346L770 337.6",
    )
    a.line("dark", 1.2, "M760 335H764M762 335V337.6M770 337.6L769 332.6H772.4")
    a.fill("bike", "M771 333h4.4l-.6 3.6h-3.2z")
    a.line("dark", 2, "M738.6 340V350.6M741.6 340V350.6")
    a.fill("gate", "M737 341V332.6Q737 329.6 740 329.6T743 332.6V341z")
    a.line("gate", 1.6, "M738 332L733.4 330.4 731 326.6")
    a.fill("skin", dot(740, 326.4, 2.3), dot(730.8, 325.8, 0.9))
    a.fill("dark", "M737.6 326Q737.4 323.2 740.2 323.2T742.8 326z")
    return str(a)


# ---------- Putting it together ----------


def layer(name: str, body: str, box: str = "0 0 800 450") -> str:
    return f'<svg class="bay-layer {name}" viewBox="{box}">{body}</svg>'


def scene() -> str:
    bus_a, bus_b = bus_shell()
    pattern = 'patternUnits="userSpaceOnUse"'
    defs = (
        "<defs>"
        '<clipPath id="bay-sun"><path d="M322 165a148 148 0 0 1 296 0q0 60-40 109H362q-40-49-40-109z"/></clipPath>'
        f'<pattern id="bay-grid" width="3.6" height="4.4" {pattern}><path fill="var(--bay-mullion)" d="M.8.8h1.8v2H.8z"/></pattern>'
        f'<pattern id="bay-floors" width="8" height="3.4" {pattern}><path fill="var(--bay-mullion)" d="M0 1h8v1H0z"/></pattern>'
        f'<pattern id="bay-fins" width="2.8" height="8" {pattern}><path fill="var(--bay-mullion)" d="M1 0h.8v8H1z"/></pattern>'
        + "".join(lit_pattern(i) for i in (0, 1))
        + '<path id="bay-gull" fill="var(--bay-gull)" d="M0 0Q8-6 17-1 19 1 20 4 23-3 31-5 39-6 45-2 36-3 30 1 24 5 21 11 18 11 16 8 13 2 0 0z"/>'
        '<path id="bay-star" d="M0-8 1.5-1.5 7 0 1.5 1.5 0 8-1.5 1.5-7 0-1.5-1.5z"/>'
        f'<g id="bay-bus-a">{bus_a}</g><g id="bay-bus-b">{bus_b}</g>'
        "</defs>"
    )
    line, length = parade()
    strip = length + 800
    height = 48
    far = Art()
    small_ferry(
        far,
        128,
        300,
        0.62,
        config.transit_categories.color_map["Golden Gate Ferry"].lower(),
    )
    small_ferry(
        far,
        300,
        289,
        0.42,
        config.transit_categories.color_map["Treasure Island Ferry"].lower(),
    )
    boat = 'transform="translate(486 351) scale(.95)"'
    train = (
        f'<div class="bay-line"><svg class="bay-parade" viewBox="0 {-height + 1} {strip} {height}"'
        f' style="width:{strip / 8:.3f}%;--bay-run:{-length / strip * 100:.4f}%;'
        '">'
        f'<g id="bay-everyone">{line}</g><use href="#bay-everyone" x="{length}"/></svg></div>'
    )
    gulls = [
        layer("bay-gull-1", gull(238, 62, 0.92, -8)),
        layer("bay-gull-2", gull(302, 40, 0.62, 10) + gull(312, 74, 0.42, 2)),
        layer("bay-gull-3", gull(674, 150, 0.5, -4) + gull(706, 136, 0.36, 6)),
    ]
    layers = [
        layer("bay-layer-sky", defs + sky()),
        layer("bay-clouds", clouds()),
        *gulls[:2],
        layer("bay-layer-city", far_city()),
        layer("bay-fog", fog()),
        layer("bay-layer-city", city()),
        gulls[2],
        layer("bay-water", water()),
        layer("bay-glint", glint()),
        layer("bay-layer-bridge", bridge()),
        layer("bay-far-ferries", str(far)),
        layer("bay-wake", f"<g {boat}>{wake()}</g>"),
        layer("bay-ferry", f"<g {boat}>{ferry()}</g>"),
        train,
        layer("bay-viaduct", viaduct()),
        layer("bay-shores", shores()),
    ]
    return "\n".join(
        [
            "{# Drawn by scripts/build_bay_scene.py: change it there, not here. #}",
            '<div class="bay-scene" aria-hidden="true">',
            *layers,
            "</div>",
            # A different part of the parade each visit.
            "<script>document.currentScript.previousElementSibling.style.setProperty("
            "'--bay-start', `${-110 * Math.random()}s`)</script>",
            "",
        ]
    )


if __name__ == "__main__":
    markup = scene()
    OUT.write_text(markup)
    print(f"{OUT.name}: {len(markup):,} bytes")
