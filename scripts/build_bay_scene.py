"""Draw the Bay panorama: writes web/templates/partials/bay_svg.html.

    uv run python scripts/build_bay_scene.py

The scene looks southwest from the water off Treasure Island, so the landmarks sit
in their real order, left to right: Bay Bridge, downtown, Sutro Tower, Telegraph
Hill. It's a stack of same-size SVGs, so the browser can slide the
moving ones around without repainting the detailed ones. Colors are the `--bay-*`
variables in style.css, which has a day and a night set; anything in class "night"
shows only after dark. Units are the scene's own: 800 by 450.
"""

import math
import random
from pathlib import Path

OUT = Path(__file__).parent.parent / "src/clippertv/web/templates/partials/bay_svg.html"
SHORE = 272.0
SUN_X, SUN_Y, SUN_R = 470.0, 165.0, 148.0  # the sun by day, the moon by night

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
    spots = [(143, 70), (40, 40), (675, 48), (262, 22), (740, 120)]
    for x, y in spots:
        stars.raw(f'<use href="#bay-star" x="{x}" y="{y}"/>')
    small = []
    while len(small) < 30:
        x, y = rng.uniform(8, 795), rng.uniform(8, 170)
        if math.hypot(x - SUN_X, y - SUN_Y) > SUN_R + 20:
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
    a.fill(
        "hill1",
        (
            "M96 272L140 262 182 258 221 249 259 246 300 238 340 240 430 232 505 228"
            " 530 212Q541 203 552 212L566 222Q580 201 594 212L618 230 652 236 700 248"
            " 742 262 788 272z"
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


SALESFORCE = 382.0
CROWN = 93.0  # where Salesforce Tower's lit top begins


def salesforce_half(y: float) -> float:
    """Half the width of Salesforce Tower: straight sides, then a gentle taper."""
    if y > 172:
        return 15.5
    half = 15.5 - 5.2 * ((172 - y) / 104) ** 1.9
    # The corners round off just under the flat top.
    return half - (3.4 * ((68 - y) / 6) ** 2 if y < 68 else 0)


def salesforce_side(side: int, top: float, low: float, inset: float = 0) -> str:
    """One face, from the middle out to its edge, between two heights."""
    x = SALESFORCE
    ys = [y for y in (62, 63.5, 65, 68, 78, CROWN, 108, 124, 140, 156, 172) if y > top]
    ys = [top, *(y for y in ys if y < low), low]
    edge = [(x + side * (salesforce_half(y) - inset), y) for y in ys]
    return poly((x, top), *edge, (x, low))


def crown_tower(a: Art) -> None:
    """Salesforce Tower: a tapering shaft with rounded corners and a lattice top."""
    x = SALESFORCE
    a.fill("city2", salesforce_side(-1, 62, SHORE))
    a.fill("city4", salesforce_side(1, 62, SHORE))
    # Sunshades wrap the shaft floor by floor.
    a.line(
        "city3",
        0.7,
        *(
            f"M{num(x - salesforce_half(y) + 0.5)} {num(y)}H{num(x + salesforce_half(y) - 0.5)}"
            for y in (CROWN + 5 + i * 5.2 for i in range(32))
        ),
    )
    # Mullions lean in with the walls.
    for color, side in (("city1", -1), ("city5", 1)):
        a.line(
            color,
            0.6,
            *(
                "M"
                + "L".join(
                    f"{num(x + side * share * salesforce_half(y))} {num(y)}"
                    for y in (CROWN, 124, 148, 172, 262)
                )
                for share in (0.34, 0.68)
            ),
        )
    # The crown: open screens, paler than the glass below, with a slot up the middle.
    a.fill("city1", salesforce_side(-1, 64, CROWN - 1.4, 1.1))
    a.fill("city1b", salesforce_side(1, 64, CROWN - 1.4, 1.1))


def crown_lattice(a: Art) -> None:
    x = SALESFORCE
    a.line(
        "city4",
        0.6,
        *(
            f"M{num(x - salesforce_half(y) + 1)} {num(y)}H{num(x + salesforce_half(y) - 1)}"
            for y in (70, 76, 82, 88)
        ),
        *(
            f"M{num(x + share * salesforce_half(66))} 64.6"
            f"L{num(x + share * salesforce_half(CROWN))} {num(CROWN - 1.4)}"
            for share in (-0.62, -0.31, 0.31, 0.62)
        ),
    )
    a.line("city4", 1.2, f"M{num(x)} 63V{num(CROWN)}")


def pyramid(a: Art) -> None:
    """The Transamerica Pyramid. Its two wings rise straight up from the middle
    floors while the walls lean in, which gives it shoulders."""
    x, top, foot = 510.0, 72.0, 262.0

    def half(y: float) -> float:
        return (y - top) / (foot - top) * 22

    wing_foot, wing_top = 186.0, 127.0
    out = half(wing_foot)
    for side, color, cap in ((-1, "city3", "city1"), (1, "city5", "city3")):
        a.fill(
            color,
            poly(
                (x + side * out, wing_foot),
                (x + side * out, wing_top + 3),
                (x + side * (out - 2), wing_top),
                (x + side * half(wing_top), wing_top),
                (x + side * half(wing_foot - 8), wing_foot),
            ),
        )
        a.fill(
            cap,
            poly(
                (x + side * out, wing_top + 3),
                (x + side * (out - 2), wing_top),
                (x + side * half(wing_top), wing_top),
                (x + side * half(wing_top + 3), wing_top + 3),
            ),
        )
    a.fill("city2", poly((x, top), (x - half(foot), foot), (x, foot)))
    a.fill("city4", poly((x, top), (x + half(foot), foot), (x, foot)))
    a.line(
        "city1",
        0.9,
        *(
            f"M{num(x - half(y) + 0.8)} {num(y)}H{num(x + half(y) - 0.8)}"
            for y in (120 + i * 5 for i in range(28))
        ),
        extra='stroke-dasharray="1.6 1"',
    )
    # The spire is solid, clad in aluminum.
    a.fill("glass", poly((x, top), (x - half(114), 114), (x, 114)))
    a.fill("city1", poly((x, top), (x + half(114), 114), (x, 114)))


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
        (370, 23, 100),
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
    # Its own colors, warmest on top, so it stands out from the pale moon behind.
    for color, top, low in (
        ("sun4", 64, 74),
        ("sun3", 74, 83),
        ("sun1", 83, CROWN - 1.4),
    ):
        crown.fill(color, *(salesforce_side(side, top, low, 1.1) for side in (-1, 1)))
    a.raw(f'<g class="night">{lit}{crown}</g>')
    crown_lattice(a)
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
    # Coit Tower: a fluted shaft, tall arches around the lookout, and a smaller
    # ring of them set back on top.
    c = 640.0
    a.fill("stone", rect(c - 5.4, 170, 10.8, 42), rect(c - 6.2, 160.4, 12.4, 10.4))
    a.fill("stone2", rect(c + 1.6, 170, 3.8, 42), rect(c + 2, 160.4, 4.2, 10.4))
    a.line("stone2", 0.6, *(f"M{num(c + dx)} 173V212" for dx in (-3.4, -1.4, 0.4)))
    a.line("rust", 0.5, f"M{num(c + 3.4)} 173V212")
    a.fill("stone2", rect(c - 6.2, 170.2, 12.4, 1.2))
    a.fill(
        "city5",
        *(
            f"M{num(c + dx - 0.75)} 169V163.4a.75 .75 0 0 1 1.5 0V169z"
            for dx in (-4.6, -2.3, 0, 2.3, 4.6)
        ),
    )
    a.fill("stone", rect(c - 4.2, 155.6, 8.4, 4), rect(c - 6.8, 159.4, 13.6, 1.4))
    a.fill("stone2", rect(c + 1.4, 155.6, 2.8, 4), rect(c + 2, 159.4, 4.8, 1.4))
    a.fill("city5", *(rect(c + dx - 0.5, 157, 1, 2.2) for dx in (-2.7, -0.9, 0.9, 2.7)))
    a.fill("stone", rect(c - 4.6, 154.8, 9.2, 1))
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
    for y, x0, x1 in [(242, 602, 678), (256, 582, 698)]:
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
    """The Embarcadero: Ferry Building, pier sheds."""
    a.fill("city5", "M284 273L288 262H704L712 273z")
    # Pier sheds either side, each with its arch.
    for x, w in [
        (500, 34),
        (546, 34),
        (592, 34),
        (638, 34),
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
    a.fill("city3", "M42 196L54 206 66 224 82 246 104 262 126 274H40L44 230 40 208z")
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
            "M5 229Q3 219 9 214 4 204 12 200 18 194 23 200 25 197 30 200 34 192 41 197 48 196 49 204"
            " 55 206 52 214 56 219 51 226L45 219 34 215 24 218 14 230z"
            "M0 274L4 258Q10 248 18 254 22 244 30 251 38 246 43 256 52 254 57 263 68 262"
            " 74 269L92 274z"
        ),
    )
    a.fill("palm", "M13 220Q14 211 22 211 23 202 31 203 36 196 42 200L32 209 22 216z")


def hangers() -> list[str]:
    """The upright cables, from the road to the main cable."""
    return [
        f"M{num(bridge_x(s))} {num(bridge_y(s, ROAD))}V{num(bridge_y(s, cable_height(s)))}"
        for s in range(0, SPAN_END + 1, 145)
    ]


def bridge() -> str:
    a = Art()
    yerba_buena(a)
    steps = [i * 145 for i in range(int(SPAN_END / 145) + 1)]
    # Hangers.
    a.line("cable", 0.6, *hangers())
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

        def y(h, s=s):
            return bridge_y(s, h)

        def half(h, k=k):
            return (15 - 4.5 * h) * k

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
    lamps = Art()
    lamps.line(
        "sun2",
        2,
        *(
            f"M{num(bridge_x(s))} {num(bridge_y(s, ROAD + 0.012))}h0"
            for s in range(100, SPAN_END, 290)
        ),
        extra='stroke-linecap="round"',
    )
    lamps.fill("gate", *(dot(bridge_x(s), bridge_y(s, 1.03), 1.8) for s in TOWERS))
    a.raw(night(lamps))
    return str(a)


def bay_lights() -> str:
    """The Bay Lights, after dark: every eighth cable brightens together, each set
    a beat after the one before, so a ripple runs along the bridge to the city."""
    beats, period = 8, 5.6
    # Cables behind the island's trees stay dark.
    lit = [cable for cable in hangers() if float(cable[1:].split()[0]) > 64]
    out = []
    for beat in range(beats):
        cables = Art()
        cables.line("star", 1.3, *lit[beat::beats], extra='stroke-dasharray="2 3"')
        delay = num((beat - beats) * period / beats)
        out.append(
            f'<g class="bay-lights" style="animation-delay:{delay}s">{cables}</g>'
        )
    return f'<g class="night">{"".join(out)}</g>'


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
    bands("water1", 280, 326, 6, 10, (0, 34), (766, 799))
    bands("water2", 330, 396, 7, 12, (6, 60), (740, 794))
    # Each band breaks up into the next, and the last into the page.
    chop("water2", 312, 330, 26, (90, 240), (3, 6), (30, 770))
    chop("water1", 326, 344, 16, (90, 220), (2.4, 4.6), (40, 760))
    bands("water3", 402, 410, 7, 9, (70, 150), (600, 690))
    chop("water3", 380, 402, 26, (90, 240), (3, 6), (60, 740))
    chop("water2", 398, 412, 12, (90, 200), (2.4, 4.4), (90, 710))
    chop("water3", 412, 426, 16, (110, 230), (2.4, 5), (110, 600))
    # The city and the bridge, dark on the near-shore water.
    chop("water2", 278, 312, 26, (30, 110), (1.4, 3))
    chop("city3", 273.5, 284, 16, (24, 80), (1.4, 2.6), (280, 730))
    chop("water1", 346, 390, 9, (50, 130), (1.4, 3))
    chop("water3", 350, 378, 7, (70, 160), (2, 3.6))
    # Paper showing through at the edges, like a worn print.
    a.fill(
        "paper",
        shard(0, 301, 70, 3),
        shard(742, 312, 58, 3),
        shard(0, 345, 76, 4),
        shard(728, 341, 72, 3),
        shard(430, 414, 130, 2.4),
        shard(200, 421, 120, 2.4),
    )
    return str(a)


def glint() -> str:
    """The sun on the water, straight below it: as wide as it is where it meets the
    horizon, its bands upside down, breaking into slivers as they come closer."""
    a = Art()
    rng = random.Random(9)
    horizon = math.sqrt(SUN_R**2 - (SHORE - SUN_Y) ** 2)
    y = 275.5
    while y < 402:
        t = (y - 275.5) / 126.5
        half = horizon * (1.12 + 0.16 * t)
        # A long sliver near the middle of every row, and a shorter one out to each
        # side, so the light is solid at the center and ragged at the edges.
        slivers = [(rng.uniform(-0.26, 0.26), rng.uniform(0.6, 1.15))]
        for side in (-1, 1):
            w = rng.uniform(0.3, 0.66)
            slivers.append((side * (rng.uniform(0.74, 1.06) - w / 2), w))
        for middle, share in slivers:
            band = "sun3" if t + rng.uniform(-0.15, 0.15) < 0.2 else "glint"
            if band == "glint" and rng.random() < 0.25:
                band = "sun2"
            w = share * half
            x = SUN_X + middle * half - w / 2
            lean = rng.uniform(0.3, 0.7)
            a.fill(band, shard(x, y + rng.uniform(-1.4, 1.4), w, 1.9 + 1.7 * t, lean))
        y += 3.9 + 1.9 * t
    return str(a)


# ---------- Ferries ----------


def person(x: float, y: float, coat: str) -> str:
    return (
        f'<path fill="{coat}" d="M{num(x - 1.5)} {num(y)}v-4.6q0-1.6 1.5-1.6t1.5 1.6v4.6z"/>'
        f'<circle fill="var(--bay-skin)" cx="{num(x)}" cy="{num(y - 7.4)}" r="1.2"/>'
    )


def ferry() -> str:
    """One of San Francisco Bay Ferry's Hydrus-class catamarans from the side, bow to
    the right, floating at y = 0: white, with green, sky and royal blue sweeping up
    toward the bow, dark bands of glass, and a wheelhouse whose windows lean out."""
    a = Art()
    # Railings and life rafts on the open foredeck, behind the bulwark.
    a.line("shade", 1, "M200-37H244M200-31.4H244M213-37V-24M223-37V-24M233-37V-24")
    a.fill("white", "M214-41.4h14q2 0 2 2v4.4q0 2-2 2h-14q-2 0-2-2v-4.4q0-2 2-2z")
    a.line("shade", 0.9, "M217-41.4v8.4M225-41.4v8.4")
    # Hull, main cabin and upper cabin in one white shape; the roof slopes to the bow.
    body = (
        "M1-21L3-21 10-47H22L34-68Q36-71 41-71H150L198-56Q202-55 202-52L200-48"
        "Q207-44 211-38 215-32 215-25H233Q234-38 243-37 253-34 257-24L250 0H2z"
    )
    a.raw(f'<clipPath id="bay-hull"><path d="{body}"/></clipPath>')
    a.fill("white", body)
    # The sweep of color, laid over hull and cabins alike.
    a.raw(
        '<g clip-path="url(#bay-hull)">'
        '<path fill="var(--bay-ferry-green)" d="M52 0Q104-14 152-68L178-62Q150-20 98 0z"/>'
        '<path fill="var(--bay-ferry-sky)" d="M94 0Q146-18 176-63L206-52 204-46Q172-34 134 0z"/>'
        '<path fill="var(--bay-ferry-blue)" d="M130 0Q162-34 206-49L262-49V0z"/>'
        '<path fill="var(--bay-white)" d="M146-72L204-56V-52L176-60 146-66z"/>'
        "</g>"
    )
    # Waterline, and the rub rail that steps up toward the bow.
    a.fill("navy", "M2-3.6H251.2L248 9H7Q2 6 2-3.6z")
    a.line("shade", 1.6, "M0-20.6H172L180-25.4H256.6")
    # Glass: the upper deck's tapers to a point, the main deck's runs to the bow.
    a.fill("pane2", "M37-52.6Q44-65.4 60-65.6H124Q138-65 147-59.6 136-53 122-52.6z")
    a.fill("pane2", "M22-41.6H184Q197-41 206-34.4 203-32 197-32H26Q22-32 22-36z")
    a.line(
        "navy",
        0.8,
        "".join(f"M{x}-65.4V-52.8" for x in range(54, 130, 10)),
        "".join(f"M{x}-41.4V-32.2" for x in range(40, 190, 11)),
    )
    a.fill(
        "glass2",
        *(poly((x, -64.6), (x + 5, -64.6), (x, -57)) for x in range(65, 120, 20)),
        *(poly((x, -40.8), (x + 5, -40.8), (x, -34)) for x in range(52, 180, 22)),
    )
    # Boarding doors.
    for x in (30, 116):
        a.fill("shade", rect(x - 1.2, -43.6, 12.4, 22.4))
        a.fill("navy", rect(x, -42.4, 10, 21.2))
    # The stern: open decks, a rail, passengers, and an exhaust hood.
    a.raw(
        "".join(
            person(x, -47, coat)
            for x, coat in ((13.5, "#d9482b"), (18, "#f0a73a"), (25, "#2b7f86"))
        )
    )
    a.line("shade", 0.9, "M9.6-53H28M9.6-50H28M10-53V-47M16-53V-47M22-53V-47")
    a.fill("shade", "M38-71V-80Q38-86 45-86H50V-71z")
    a.fill("white", "M38-79Q38-86 45-86H53V-81H46V-79z")
    a.fill("white", rect(29, -72.4, 126, 2.6))
    a.fill("white", rect(62, -76.4, 11, 4.6), rect(77, -76.4, 11, 4.6))
    a.line(
        "shade", 0.9, "M65.6-76.4V-71.8M69.4-76.4V-71.8M80.6-76.4V-71.8M84.4-76.4V-71.8"
    )
    # Wheelhouse: the glass leans out over the deck below.
    a.fill("white", "M100-72L104-91H164L156-70.6z")
    a.fill(
        "pane2",
        "M107.4-77.6L109.6-88H119V-77.6z",
        "M121-77.6V-88H133V-77.6z",
        "M135-77.6V-88H147L146-77.6z",
        "M148-77.6L149-88H160.4L156.4-77.6z",
    )
    a.fill("glass2", "M110.4-87H115L109-80zM122-87H128L122-80zM136-87H142L136-80z")
    a.fill("white", "M99-94.4H168L165.6-90.4H101z")
    a.line("shade", 0.9, "M101-90.2H165.4")
    # Mast, radar and searchlights.
    a.line("shade", 2.4, "M128-94.4V-113")
    a.line("shade", 1.3, "M121-112H135M123.6-106H132.4M136-98.4H148M142-98.4V-94.4")
    a.fill("navy", dot(108, -97.4, 2.4), dot(160, -97.4, 2.4))
    a.fill("gate", "M128-119L137-116.6 128-114.2z")
    a.line("shade", 0.9, "M128-112V-119")
    lamps = Art()
    lamps.fill("star", dot(128, -119.6, 1.6))
    lamps.fill("red", dot(101, -96, 1.4))
    a.raw(night(lamps))
    return str(a)


def wake() -> str:
    a = Art()
    a.fill(
        "foam",
        (
            "M-34 8L2 4Q10-3 18 1L60 5 130 3 236 4 254-3 268 1 322 0 292 5 344 8 256 9"
            " 300 13 210 11 120 14 40 11-10 13 10 9z"
        ),
    )
    a.fill("water2", shard(50, 8, 110, 1.6), shard(168, 7, 80, 1.4))
    return str(a)


# ---------- Putting it together ----------


def layer(name: str, body: str, box: str = "0 0 800 450") -> str:
    return f'<svg class="bay-layer {name}" viewBox="{box}">{body}</svg>'


def scene() -> str:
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
        "</defs>"
    )
    boat = 'transform="translate(159 389) scale(.86)"'
    trail = 'transform="translate(374 389) scale(-.86 .86)"'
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
        layer("bay-layer-city", city()),
        gulls[2],
        layer("bay-water", water()),
        layer("bay-glint", glint()),
        layer("bay-layer-bridge", bridge()),
        layer("bay-layer-bridge", bay_lights()),
        # The wake is in front, so the hull dips into it as the ferry bobs.
        layer("bay-ferry", f"<g {boat}>{ferry()}</g>"),
        layer("bay-wake", f"<g {trail}>{wake()}</g>"),
    ]
    return "\n".join(
        [
            "{# Drawn by scripts/build_bay_scene.py: change it there, not here. #}",
            '<div class="bay-scene" aria-hidden="true">',
            *layers,
            "</div>",
            "",
        ]
    )


if __name__ == "__main__":
    markup = scene()
    OUT.write_text(markup)
    print(f"{OUT.name}: {len(markup):,} bytes")
