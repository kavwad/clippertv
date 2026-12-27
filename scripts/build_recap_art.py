"""Cut the drawings the season recap uses into src/clippertv/share/art.

The Bay scene and the ferry come from ``build_bay_scene.py`` with the site's day
or night colors filled in; the two trains are drawn here. Each file is a bare
piece of SVG, in its own units, that ``share/recap_cards.py`` places on a card.

    uv run python scripts/build_recap_art.py
"""

import re
from pathlib import Path

import build_bay_scene as bay

ROOT = Path(__file__).parent.parent
OUT = ROOT / "src/clippertv/share/art"
CSS = (ROOT / "src/clippertv/web/static/style.css").read_text()
PAPER, NIGHT_PAPER = "#faf6e9", "#0b202b"


def palettes() -> tuple[dict[str, str], dict[str, str]]:
    """The ``--bay-*`` colors by day and by night."""
    found = []
    for start in ("\n.bay-scene {", '[data-theme="dark"] .bay-scene {'):
        block = CSS[CSS.index(start) :]
        block = block[: block.index("}")]
        found.append(dict(re.findall(r"--bay-([\w-]+): ([^;]+);", block)))
    # Trains only: the site's scene has none.
    day = found[0] | {"paper": PAPER, "silver": "#dfe5e3", "steel": "#a9b8b8"}
    return day, day | found[1] | {"paper": NIGHT_PAPER}


DAY, NIGHT = palettes()


def paint(markup: str, colors: dict[str, str]) -> str:
    if colors is DAY:
        markup = re.sub(r'<g class="night">', '<g display="none">', markup)
    return re.sub(r"var\(--bay-([\w-]+)\)", lambda m: colors.get(m[1], "none"), markup)


def scene(colors: dict[str, str], prefix: str) -> str:
    """The whole panorama. ``prefix`` keeps two on a page from sharing ids."""
    layers = re.findall(
        r'<svg class="bay-layer [\w-]+" viewBox="0 0 800 450">(.*?)</svg>',
        bay.scene(),
        re.S,
    )
    markup = "".join(f"<g>{layer}</g>" for layer in layers)
    return paint(re.sub(r'(id="|#)bay-', rf"\1{prefix}-", markup), colors)


def wheels(a: bay.Art, *xs: float, r: float) -> None:
    a.fill("navy", *(bay.dot(x, -r, r) for x in xs))
    a.fill("shade", *(bay.dot(x, -r, r * 0.42) for x in xs))


def bart() -> str:
    """Two cars of the new fleet, 239 long, facing right."""
    a = bay.Art()
    for i, x in enumerate((0, 121)):
        end = x + 118
        if i:
            a.fill(
                "silver",
                f"M{x}-4V-25.6H{end - 11}Q{end - 5}-25.6 {end - 3}-20L{end}-9V-4z",
            )
            a.fill(
                "navy",
                f"M{end - 14}-25.6H{end - 11}Q{end - 5}-25.6 {end - 3}-20L{end}-9V-6.6"
                f"H{end - 5}L{end - 11}-14z",
            )
            a.fill(
                "glass2",
                f"M{end - 10}-23.4H{end - 8}Q{end - 6}-22 {end - 4.4}-14H{end - 8}z",
            )
            a.fill("sun1", bay.rect(end - 3, -8.6, 2.6, 1.6))
        else:
            a.fill("silver", bay.rect(x, -25.6, 118, 21.6))
        length = 104 if i else 118
        a.fill(
            "#1f86c0", bay.rect(x, -9.4, length, 3), bay.rect(x, -25.6, length - 1, 1.5)
        )
        a.fill("shade", bay.rect(x, -6.4, 118 - 4 * i, 2.4))
        # Three doors a side, windows between.
        doors = (18, 53, 88)
        a.fill(
            "pane2",
            *(bay.rect(x + dx, -21, w, 9.6) for dx, w in ((3, 13), (32, 19), (67, 19))),
        )
        if not i:
            a.fill("pane2", bay.rect(x + 102, -21, 13, 9.6))
        a.fill(
            "glass2",
            *(
                bay.poly((x + dx, -20.6), (x + dx + 6, -20.6), (x + dx, -13))
                for dx in (3.6, 32.6, 67.6)
            ),
        )
        a.fill("shade", *(bay.rect(x + d, -22.6, 12, 16.4) for d in doors))
        a.fill(
            "pane2",
            *(bay.rect(x + d + o, -21, 3.8, 9.6) for d in doors for o in (1.4, 6.8)),
        )
        a.fill("navy", bay.rect(x + 8, -4, 24, 2.4), bay.rect(x + 84, -4, 24, 2.4))
        wheels(a, x + 13, x + 27, x + 89, x + 103, r=2.5)
    a.fill("navy", bay.rect(117, -22, 5, 17))
    return str(a)


def caltrain() -> str:
    """The double-deck electrics, 251 long: white sides, red ends."""
    a = bay.Art()
    for i, x in enumerate((0, 127)):
        end = x + 124
        if i:
            a.fill(
                "white", f"M{x}-4V-33H{end - 16}Q{end - 8}-33 {end - 4}-22L{end}-10V-4z"
            )
            a.fill(
                "#cf2030",
                f"M{end - 30}-33H{end - 16}Q{end - 8}-33 {end - 4}-22L{end}-10V-4"
                f"H{end - 44}Q{end - 32}-16 {end - 30}-33z",
            )
            a.fill(
                "navy",
                f"M{end - 15}-30H{end - 13}Q{end - 8}-28 {end - 5.4}-19H{end - 15}z",
            )
            a.fill("glass2", f"M{end - 14}-29H{end - 12}L{end - 10.4}-21H{end - 14}z")
            a.fill("sun1", bay.rect(end - 4.6, -11, 3, 1.8))
        else:
            a.fill("white", bay.rect(x, -33, 124, 29))
            a.fill("#cf2030", f"M{x}-33H{x + 10}Q{x + 12}-16 {x + 24}-4H{x}z")
        a.fill(
            "steel", bay.rect(x + (24 if not i else 0), -6.6, 100 if not i else 81, 2.6)
        )
        n0, n1 = (14, 120) if not i else (4, 90)
        a.fill(
            "pane2",
            bay.rect(x + n0, -30, n1 - n0, 8),
            bay.rect(x + n0 + 10, -17, n1 - n0 - 24, 8),
        )
        a.line(
            "steel",
            0.8,
            *(
                f"M{bay.num(x + n0 + 10.6 * j)}-30v8"
                for j in range(1, int((n1 - n0) / 10.6) + 1)
            ),
            *(
                f"M{bay.num(x + n0 + 10 + 10.6 * j)}-17v8"
                for j in range(1, int((n1 - n0 - 24) / 10.6) + 1)
            ),
        )
        a.fill(
            "glass2",
            *(
                bay.poly(
                    (x + n0 + 1 + 21.2 * j, -29.4),
                    (x + n0 + 7 + 21.2 * j, -29.4),
                    (x + n0 + 1 + 21.2 * j, -24),
                )
                for j in range(4)
            ),
        )
        door = x + n1 - 13
        a.fill("#cf2030", bay.rect(door, -20, 11, 15))
        a.fill(
            "pane2",
            bay.rect(door + 1.4, -18.4, 3.6, 9),
            bay.rect(door + 6, -18.4, 3.6, 9),
        )
        a.fill("navy", bay.rect(x + 8, -4, 24, 2.4), bay.rect(x + 88, -4, 24, 2.4))
        wheels(a, x + 13, x + 27, x + 93, x + 107, r=2.6)
    a.fill("navy", bay.rect(123, -28, 5, 23))
    a.line("navy", 1, "M52-33.5h14M56-33.5l9-5-6-6M52-44.5h14")
    return str(a)


def main() -> None:
    OUT.mkdir(exist_ok=True)
    art = {
        "bay-day": scene(DAY, "day"),
        "bay-night": scene(NIGHT, "night"),
        "ferry": paint(bay.ferry(), DAY),
        "bart": paint(bart(), DAY),
        "caltrain": paint(caltrain(), DAY),
    }
    for name, markup in art.items():
        (OUT / f"{name}.svg").write_text(markup + "\n")
        print(f"{name}.svg: {len(markup):,} bytes")


if __name__ == "__main__":
    main()
