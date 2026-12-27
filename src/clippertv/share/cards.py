"""The share images, each a pure function from numbers to a 1080x1350 SVG.

Nothing here shows money, times of day or stations: these get posted in
public, and a rider's usual stations can give away home and work.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta

from clippertv.share.draw import (
    CREAM,
    GOLD,
    HEIGHT,
    INK,
    MARGIN,
    PAPER,
    RED,
    TEAL,
    WHITE,
    WIDTH,
    can_draw,
    fit,
    label,
    luminance,
    poster_color,
    readable_on,
    text_width,
)

INNER = WIDTH - 2 * MARGIN
RIGHT = WIDTH - MARGIN
# Big numerals and capitals. At their natural spacing some pairs (17, 41, 51)
# touch at poster sizes, so they get a hair more.
LOOSE = 0.022
CAP = 0.72  # height of the display font's capitals, in ems
YELLOW = "#ffad2b"


@dataclass(frozen=True)
class Slice:
    """One system's rides and color in the stacked bar."""

    name: str
    rides: int
    color: str


@dataclass(frozen=True)
class System:
    """A system that takes Clipper, and whether the rider has ridden it."""

    name: str
    color: str
    ridden: bool


def _svg(background: str, body: str) -> str:
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{WIDTH}" height="{HEIGHT}"'
        f' viewBox="0 0 {WIDTH} {HEIGHT}">'
        f'<rect width="{WIDTH}" height="{HEIGHT}" fill="{background}"/>{body}</svg>'
    )


def _eyebrow(text: str, color: str, stripes: Sequence[str]) -> str:
    lines = "".join(
        f'<path d="M{102 - 4.9 * i:.1f} {64 + 11 * i}h104l-2.7 6h-104z" fill="{c}"'
        ' transform="translate(-26)"/>'
        for i, c in enumerate(stripes)
    )
    size = fit(text, "mono", 30, INNER - 136, 0.12)
    return lines + label(208, 89, text.upper(), size, color, font="mono", spacing=0.12)


def _footer(ink: str, tv: str, mark: Sequence[str]) -> str:
    c1, c2, c3 = mark
    return (
        f'<g transform="translate({MARGIN},1243) scale(1.318)" fill="none"'
        ' stroke-width="4">'
        f'<path stroke="{c1}" d="M43 2H18a16 16 0 0 0 0 32h12"/>'
        f'<path stroke="{c2}" d="M40.5 7.5H18a10.5 10.5 0 0 0 0 21h15"/>'
        f'<path stroke="{c3}" d="M38 13H18a5 5 0 0 0 0 10h17.5"/></g>'
        + label(144, 1283, "Clipper", 46, ink, font="wordmark", spacing=-0.02)
        + label(286, 1283, "TV", 46, tv, font="wordmark", spacing=-0.02)
        + label(RIGHT, 1277, "clippertv.app", 28, ink, font="bold", anchor="end")
    )


LIGHT_FOOTER = (INK, RED, ("#12474a", "#df4825", "#f5a321"))
LIGHT_STRIPES = ("#d74727", YELLOW, "#176765")


def owner(name: str | None, thing: str) -> str:
    """ "Sam's 2026", or "My 2026" without a name we have the letters for."""
    if not name or len(name) > 24 or not can_draw(name.upper(), "mono"):
        return f"My {thing}"
    return f"{name}’s {thing}"


# --- Rides in a month or year -------------------------------------------------

BAR_TOP, BAR_HEIGHT = 800, 370
_MIN_SLICE = 36  # narrower ones can't hold a readable label
_MORE = "#66756e"


def rides_card(
    title: str, total: int, note: Sequence[str], slices: Sequence[Slice]
) -> str:
    """Total rides, a sun, and the systems as a bar it sets behind.

    ``note`` is up to two short lines under the total, such as "56 more" and
    "than in 2025".
    """
    number = f"{total:,}"
    size = fit(number, "display", 350, 470, LOOSE)
    body = [
        _eyebrow(title, "#12474a", LIGHT_STRIPES),
        _sun(),
        label(MARGIN - 6, 398, number, size, TEAL, spacing=LOOSE),
        label(
            MARGIN - 2, 536, "RIDE" if total == 1 else "RIDES", 156, RED, spacing=LOOSE
        ),
    ]
    # Kept clear of the sun, which starts about 340px in at this height.
    note_size = min((fit(line, "text", 37, 330) for line in note), default=37)
    for i, line in enumerate(note[:2]):
        body.append(label(MARGIN, 602 + i * 48, line, note_size, INK, font="text"))
    body.append(bar(slices))
    body.append(_footer(*LIGHT_FOOTER))
    return _svg(PAPER, "".join(body))


def _sun() -> str:
    """The sun, with the bar's shadow falling on it so it sits behind."""
    base = BAR_TOP
    bands = "".join(
        f'<rect x="400" y="{y}" width="640" height="{h}" fill="{c}"/>'
        for y, h, c in (
            (400, 150, "#fbb43d"),
            (549, 101, "#fa9131"),
            (649, 91, "#f77232"),
            (739, 62, "#e6492b"),
        )
    )
    bird = '<path d="M0 0q11-2 18 6 6-12 23-12Q25-2 19 12 13 4 0 0"/>'
    return (
        "<defs>"
        '<clipPath id="sun"><circle cx="715" cy="714" r="300"/></clipPath>'
        f'<clipPath id="sky"><rect width="{WIDTH}" height="{base}"/></clipPath>'
        '<linearGradient id="dusk" x1="0" y1="0" x2="0" y2="1">'
        '<stop offset="0" stop-color="#5c1408" stop-opacity="0"/>'
        '<stop offset=".55" stop-color="#5c1408" stop-opacity=".16"/>'
        '<stop offset="1" stop-color="#4a0f08" stop-opacity=".62"/>'
        "</linearGradient>"
        '<filter id="soft" x="-20%" y="-100%" width="140%" height="300%">'
        '<feGaussianBlur stdDeviation="11"/></filter>'
        "</defs>"
        '<g clip-path="url(#sky)">'
        f'<g clip-path="url(#sun)">{bands}'
        f'<path fill="{PAPER}" d="M400 548l330-7 90 5-90 7zM620 652l240-8 200 4-190'
        ' 8zM380 742l280-8 120 6-140 6z"/>'
        f'<rect x="400" y="{base - 130}" width="640" height="130" fill="url(#dusk)"/>'
        "</g>"
        # The bar lifts off the paper too, more faintly.
        f'<rect x="-40" y="{base - 6}" width="{WIDTH + 80}" height="40"'
        f' fill="{INK}" opacity=".34" filter="url(#soft)"/></g>'
        f'<g fill="#103844"><g transform="translate(560,330) scale(1.5)">{bird}</g>'
        f'<g transform="translate(650,365)">{bird}</g></g>'
    )


def bar_slices(slices: Sequence[Slice]) -> list[tuple[Slice, float]]:
    """Slices with their widths, biggest first, the thinnest as one "N more"."""
    ranked = sorted((s for s in slices if s.rides), key=lambda s: (-s.rides, s.name))
    total = sum(s.rides for s in ranked)
    if not total:
        return []
    kept = [s for s in ranked if s.rides / total * WIDTH >= _MIN_SLICE]
    rest = ranked[len(kept) :]
    if len(rest) == 1:
        kept, rest = ranked, []
    if rest:
        kept.append(Slice(f"{len(rest)} more", sum(s.rides for s in rest), _MORE))
    # A sliver is widened to hold its label; the others give up the room.
    wide = [max(s.rides / total * WIDTH, 0) for s in kept]
    short = sum(max(_MIN_SLICE - w, 0) for w in wide)
    roomy = sum(w for w in wide if w > _MIN_SLICE)
    return [
        (s, _MIN_SLICE if w <= _MIN_SLICE else w - short * w / roomy)
        for s, w in zip(kept, wide, strict=True)
    ]


def bar(
    slices: Sequence[Slice],
    top: float = BAR_TOP,
    height: float = BAR_HEIGHT,
    margin: float = MARGIN,
    scale: float = 1,
) -> str:
    """The systems side by side; ``scale`` sizes the lettering."""
    gap = 6
    foot = top + height - 30 * scale
    parts = []
    x = 0.0
    placed = bar_slices(slices)
    for i, (s, width) in enumerate(placed):
        last = i == len(placed) - 1
        draw = width if last else width - gap
        ink = readable_on(s.color)
        parts.append(
            f'<rect x="{x:.1f}" y="{top}" width="{draw:.1f}"'
            f' height="{height}" fill="{s.color}"/>'
            # A lit top edge, as if the sun were just behind it.
            f'<rect x="{x:.1f}" y="{top}" width="{draw:.1f}" height="5"'
            f' fill="{CREAM}" opacity=".38"/>'
        )
        name, number = s.name.upper(), f"{s.rides:,}"
        inset = margin if i == 0 else 26
        room = draw - inset - 18
        name_size = fit(name, "display", 54 * scale, room, LOOSE)
        if name_size >= 34:
            number_size = fit(
                number, "display", min(150 * scale, width * 0.42), room, LOOSE
            )
            parts.append(label(x + inset, foot, name, name_size, ink, spacing=LOOSE))
            parts.append(
                label(
                    x + inset - 2,
                    foot - name_size * 0.72 - 20 * scale,
                    number,
                    number_size,
                    ink,
                    spacing=LOOSE,
                )
            )
        else:
            text = f"{name}  {number}"
            size = fit(
                text, "display", min(54 * scale, width * 0.62), height - 60, LOOSE
            )
            cx = x + draw / 2 + size * 0.35
            parts.append(
                label(
                    cx,
                    foot,
                    text,
                    size,
                    ink,
                    spacing=LOOSE,
                    extra=f'transform="rotate(-90 {cx:.1f} {foot})"',
                )
            )
        x += width
    return "".join(parts)


# --- Rides by month -----------------------------------------------------------

_GROUND = 1130
_SKY = "#fa9131"
_SKYLINE_TOP = 660  # the tallest building's roof, with its number above


def skyline_card(title: str, months: Sequence[tuple[date, int]]) -> str:
    """Rides by month as a skyline at sunset, a lit window for each ride."""
    total = sum(rides for _, rides in months)
    number = f"{total:,}"
    size = fit(number, "display", 300, 560, LOOSE)
    word_x = MARGIN + text_width(number, "display", size, LOOSE) + 30
    body = [
        '<circle cx="770" cy="800" r="330" fill="#fbb43d"/>',
        _eyebrow(title, TEAL, (RED, CREAM, TEAL)),
        label(MARGIN - 6, 380, number, size, TEAL, spacing=LOOSE),
        label(word_x, 380, "RIDES", 130, WHITE, spacing=LOOSE),
    ]
    slot = WIDTH / max(len(months), 6)
    left = (WIDTH - slot * len(months)) / 2
    width = slot - 6
    most = max(rides for _, rides in months)
    # As few windows to a floor as keeps the tallest under 20 floors.
    across = next((n for n in (2, 3, 4) if most <= n * 20), 4)
    each = max(1, math.ceil(most / (across * 20)))  # rides to a window
    floors = max(math.ceil(most / each / across), 6)
    lobby, roof = 56, 16
    pitch = (_GROUND - _SKYLINE_TOP - lobby - roof) / floors
    side = min(14.0, width * 0.16)
    pane = (width - 2 * side) / (across + (across - 1) * 0.35)
    for i, (month, rides) in enumerate(months):
        x = left + i * slot + 3
        lit = math.ceil(rides / each)
        height = lobby + (roof + math.ceil(lit / across) * pitch if lit else 0)
        top = _GROUND - height
        middle = x + width / 2
        body.append(
            f'<rect x="{x:.1f}" y="{top:.1f}" width="{width:.1f}"'
            f' height="{height:.1f}" fill="{TEAL}"/>'
        )
        for w in range(lit):
            floor, col = divmod(w, across)
            body.append(
                f'<rect x="{x + side + col * pane * 1.35:.1f}"'
                f' y="{_GROUND - lobby - (floor + 1) * pitch:.1f}"'
                f' width="{pane:.1f}" height="{pitch * 0.64:.1f}" rx="1.5"'
                ' fill="#ffd073"/>'
            )
        count = f"{rides:,}"
        count_size = fit(count, "display", 54, width - 6, LOOSE)
        body.append(
            label(
                middle,
                top - 16,
                count,
                count_size,
                TEAL,
                spacing=LOOSE,
                anchor="middle",
            )
        )
        body.append(
            label(
                middle,
                _GROUND - 18,
                f"{month:%b}"[0],
                26,
                "#a6ded7",
                font="mono",
                anchor="middle",
            )
        )
    body.append(
        f'<rect y="{_GROUND}" width="{WIDTH}" height="{HEIGHT - _GROUND}"'
        ' fill="#0b202b"/>'
    )
    body.append(_footer(WHITE, GOLD, (WHITE, WHITE, GOLD)))
    return _svg(_SKY, "".join(body))


# --- Systems ridden -----------------------------------------------------------


def systems_card(title: str, systems: Sequence[System]) -> str:
    """Every system that takes Clipper, the ridden ones filled in."""
    ridden = [s for s in systems if s.ridden]
    left = len(systems) - len(ridden)
    number = str(len(ridden))
    num_width = text_width(number, "display", 345, LOOSE)
    x = MARGIN + num_width + 34
    body = [
        _eyebrow(title, "#12474a", LIGHT_STRIPES),
        label(MARGIN - 6, 398, number, 345, RED, spacing=LOOSE),
        label(x, 262, "TRANSIT", 134, TEAL, spacing=LOOSE),
        label(
            x,
            376,
            "SYSTEM" if len(ridden) == 1 else "SYSTEMS",
            134,
            TEAL,
            spacing=LOOSE,
        ),
        label(
            x + 2,
            430,
            f"{left} left to ride" if left else "Every one that takes Clipper!",
            37,
            INK,
            font="text",
        ),
    ]
    columns, gap = 4, 12
    rows = math.ceil(len(systems) / columns)
    top, bottom = 470, 1192
    width = (INNER - gap * (columns - 1)) / columns
    height = min(112, (bottom - top - gap * (rows - 1)) / rows)
    order = ridden + [s for s in systems if not s.ridden]
    for i, s in enumerate(order):
        left_x = MARGIN + (i % columns) * (width + gap)
        y = top + (i // columns) * (height + gap)
        if s.ridden:
            ink = readable_on(s.color)
            box = f'fill="{s.color}"'
        else:
            ink = "#6f7f79"
            box = 'fill="none" stroke="#c5cabb" stroke-width="2.5"'
        body.append(
            f'<rect x="{left_x + 1.25:.1f}" y="{y + 1.25:.1f}" rx="8"'
            f' width="{width - 2.5:.1f}" height="{height - 2.5:.1f}" {box}/>'
        )
        lines, size = wrap(s.name.upper(), 35, width - 30)
        for j, line in enumerate(reversed(lines)):
            body.append(
                label(
                    left_x + 15,
                    y + height - 17 - j * size * 0.92,
                    line,
                    size,
                    ink,
                    spacing=LOOSE,
                )
            )
    body.append(_footer(*LIGHT_FOOTER))
    return _svg(PAPER, "".join(body))


def wrap(text: str, size: float, width: float) -> tuple[list[str], float]:
    """``text`` on one line, or on the two that let it be biggest."""
    if text_width(text, "display", size, LOOSE) <= width or " " not in text:
        return [text], fit(text, "display", size, width, LOOSE)
    words = text.split()
    options = [[" ".join(words[:i]), " ".join(words[i:])] for i in range(1, len(words))]
    sized = [
        (min(fit(line, "display", size, width, LOOSE) for line in lines), lines)
        for lines in options
    ]
    best = max(
        sized,
        key=lambda o: (
            round(o[0], 1),
            -max(text_width(line, "display", o[0], LOOSE) for line in o[1]),
        ),
    )
    return best[1], best[0]


# --- A line's rides, counted off along a winding track ------------------------


_TWO_LINES = 225  # the biggest a two-line name can be and stay above the track


def line_card(
    eyebrow: str,
    headline: str,
    subtitle: str,
    rides: int,
    note: str,
    color: str,
) -> str:
    """A line or system in its agency's color, with a stop for every ride."""
    background = poster_color(color)
    ink = readable_on(background)
    light = ink == INK
    soft = INK if light else CREAM
    accent = INK if light else GOLD
    number = f"{rides:,}"
    number_size = fit(number, "display", 200, 330, LOOSE)
    number_width = text_width(number, "display", number_size, LOOSE)
    room = INNER - max(number_width, text_width(note, "text", 37)) - 48
    name = headline.upper()
    lines, size = wrap(name, _TWO_LINES, room)
    if len(lines) == 1:
        size = fit(name, "display", 420, room, LOOSE)
    # Capitals start level with the number, clear of the eyebrow. A small
    # single line shares the number's baseline instead.
    first = 150 + size * CAP
    if len(lines) == 1:
        first = max(first, 290)
    baselines = [first + i * size * 0.88 for i in range(len(lines))]
    body = [
        _eyebrow(eyebrow, soft, (soft,) * 3),
        *(
            label(MARGIN - size * 0.02, y, line, size, ink, spacing=LOOSE)
            for line, y in zip(lines, baselines, strict=True)
        ),
        label(
            MARGIN,
            max(baselines[-1] + 58, 400),
            subtitle,
            fit(subtitle, "text", 38, INNER),
            soft,
            font="text",
        ),
        label(RIGHT, 290, number, number_size, accent, anchor="end", spacing=LOOSE),
        label(RIGHT, 346, note, 37, soft, font="text", anchor="end"),
        winding_track(rides, background, WHITE if light else CREAM, accent),
        _footer(ink, accent, (ink, ink, accent)),
    ]
    return _svg(background, "".join(body))


@dataclass(frozen=True)
class Stop:
    """A numbered stop on the winding track."""

    n: int
    x: float
    y: float
    r: float


@dataclass(frozen=True)
class Track:
    """Where a winding track runs and which of its stops carry a number."""

    path: str
    width: float
    dots: list[tuple[float, float]]
    numbered: list[Stop]
    last: Stop


def lay_track(count: int, top: float = 640, bottom: float = 1140) -> Track:
    """``count`` stops along a track that winds down the page.

    Numbers count off by whichever step leaves fifteen or fewer. One that
    would touch another number is left out; the first and last always show.
    """
    x0, x1 = 130.0, 950.0
    rows = min(12, max(1, math.ceil(math.sqrt(count / 2)))) if count > 8 else 1
    per = max(2, math.ceil(count / rows))
    rows = math.ceil(count / per)
    pitch = min(170.0, (bottom - top) / max(rows - 1, 1))
    dx = (x1 - x0) / (per - 1)
    top += (bottom - top - pitch * (rows - 1)) / 2  # a short track sits mid-page

    def at(i: int) -> tuple[float, float]:
        row, col = divmod(i, per)
        return (x1 - col * dx if row % 2 else x0 + col * dx), top + row * pitch

    path = f"M{x0:.1f} {top:.1f}"
    for row in range(rows):
        right = row % 2 == 0
        if row == rows - 1:
            path += f"H{at(count - 1)[0]:.1f}"
            break
        half = pitch / 2
        path += f"H{x1 if right else x0:.1f}"
        path += f"a{half:.1f} {half:.1f} 0 0 {int(right)} 0 {pitch:.1f}"

    radius = min(31.0, pitch * 0.43)
    last = Stop(count, *at(count - 1), min(46.0, pitch * 0.72))
    steps = (5, 10, 25, 50, 100, 250, 500, 1000)
    step = next((s for s in steps if count / s <= 15), steps[-1])
    numbered: list[Stop] = []
    taken = [last]
    for n in [1, *range(step, count, step)]:
        stop = Stop(n, *at(n - 1), radius)
        if count > 1 and all(
            math.hypot(stop.x - o.x, stop.y - o.y) >= stop.r + o.r + 4 for o in taken
        ):
            numbered.append(stop)
            taken.append(stop)
    # Past a few hundred, single rides would run together into a dotted blur.
    dots = [at(i) for i in range(count)] if dx >= 9 else []
    return Track(path, min(22.0, pitch * 0.27), dots, numbered, last)


def winding_track(count: int, background: str, track: str, accent: str) -> str:
    laid = lay_track(count)
    parts = [
        f'<path d="{laid.path}" fill="none" stroke="{track}"'
        f' stroke-width="{laid.width:.1f}"/>'
    ]
    parts += [
        f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{laid.width * 0.26:.1f}"'
        f' fill="{background}"/>'
        for x, y in laid.dots
    ]
    dark = background if luminance(background) < 0.3 else INK
    parts += [numbered_stop(s, WHITE, dark, background, 6) for s in laid.numbered]
    parts.append(numbered_stop(laid.last, accent, readable_on(accent), background, 9))
    return "".join(parts)


def numbered_stop(s: Stop, fill: str, ink: str, ring: str, ring_width: float) -> str:
    number = f"{s.n:,}"
    size = fit(number, "display", s.r * 1.1, s.r * 1.45, LOOSE)
    return (
        f'<circle cx="{s.x:.1f}" cy="{s.y:.1f}" r="{s.r:.1f}" fill="{fill}"'
        f' stroke="{ring}" stroke-width="{ring_width}"/>'
        + label(s.x, s.y + size * 0.35, number, size, ink, anchor="middle")
    )


# --- First among friends ------------------------------------------------------

_NAVY = "#0b202b"
_ORANGE = "#ff784e"
_MINT = "#79dacf"
MAX_LANES = 7


def first_card(title: str, rides: int, others: Sequence[int]) -> str:
    """A month the rider won, with a lane for each rider as long as their rides.

    ``others`` are the friends' rides, most first. Their lanes carry no name or
    number. With more than ``MAX_LANES`` riders, only the closest get a lane.
    """
    size = fit("1ST", "display", 520, INNER * 0.72, LOOSE)
    x = MARGIN + text_width("1ST", "display", size, LOOSE) + 34
    of = f"OF {len(others) + 1:,}"
    body = [
        _eyebrow(title, CREAM, (_MINT, _ORANGE, GOLD)),
        label(MARGIN - 8, 510, "1ST", size, _ORANGE, spacing=LOOSE),
        label(x, 510, of, fit(of, "display", 170, RIGHT - x, LOOSE), CREAM),
        label(
            MARGIN,
            600,
            f"{rides:,} {'ride' if rides == 1 else 'rides'}",
            48,
            CREAM,
            font="text",
        ),
    ]
    behind = others[: MAX_LANES - 1]
    # The rider in the middle, the closest friends beside them.
    counts = [*reversed(behind[1::2]), rides, *behind[::2]]
    mine = len(behind[1::2])
    lanes = len(counts)
    top, bottom = 730, 1130
    pitch = min(100.0, (bottom - top) / (lanes - 1))
    start = (top + bottom - pitch * (lanes - 1)) / 2
    width = pitch * 0.5
    for i, count in enumerate(counts):
        y = start + i * pitch
        color = _ORANGE if i == mine else (_MINT, GOLD)[(i + (i > mine)) % 2]
        end = max(960 * count / rides, width)  # no rides still shows its dot
        body.append(
            f'<path d="M-20 {y:.1f}H{end:.1f}" stroke="{color}"'
            f' stroke-width="{width:.1f}"/>'
            f'<circle cx="{end:.1f}" cy="{y:.1f}" r="{width * 0.84:.1f}" fill="{WHITE}"'
            f' stroke="{color}" stroke-width="{width * 0.36:.1f}"/>'
        )
    body.append(_footer(CREAM, _ORANGE, (_MINT, _ORANGE, GOLD)))
    return _svg(_NAVY, "".join(body))


# --- Streaks ------------------------------------------------------------------


def _streak_poster(title: str, count: int, words: tuple[str, str], note: str) -> str:
    number = f"{count:,}"
    size = fit(number, "display", 440, 440, LOOSE)
    x = MARGIN + text_width(number, "display", size, LOOSE) + 36
    word_size = min(fit(w, "display", 170, RIGHT - x, LOOSE) for w in words)
    return "".join(
        [
            _eyebrow(title, TEAL, (RED, WHITE, TEAL)),
            label(MARGIN - 6, 486, number, size, TEAL, spacing=LOOSE),
            label(x, 486 - word_size * 0.9, words[0], word_size, RED, spacing=LOOSE),
            label(x, 486, words[1], word_size, RED, spacing=LOOSE),
            label(MARGIN, 572, note, fit(note, "bold", 37, INNER), TEAL, font="bold"),
        ]
    )


def since(first: date) -> str:
    return f"since {first:%B} {first.day}, {first.year}"


def day_streak_card(title: str, first: date, last: date) -> str:
    """Days ridden in a row, as a transit line through the calendar."""
    count = (last - first).days + 1
    sunday = first - timedelta(days=(first.weekday() + 1) % 7)
    weeks = ((last - sunday).days // 7) + 1
    top, bottom = 690.0, 1150.0
    column, x0 = 134.0, 138.0
    pitch = min(98.0, (bottom - top) / max(weeks - 1, 1))
    radius = min(33.0, pitch * 0.36)
    numbers = radius >= 13

    def at(day: date) -> tuple[float, float]:
        week, col = divmod((day - sunday).days, 7)
        return x0 + col * column, top + week * pitch

    body = [
        _streak_poster(
            title,
            count,
            ("DAYS", "IN A ROW"),
            f"Every day {since(first)}",
        )
    ]
    for col, letter in enumerate("SMTWTFS"):
        body.append(
            label(
                x0 + col * column,
                top - radius - 26,
                letter,
                26,
                TEAL,
                font="mono",
                anchor="middle",
            )
        )
    for week in range(weeks):
        start = max(first, sunday + timedelta(days=7 * week))
        end = min(last, sunday + timedelta(days=7 * week + 6))
        x_start = at(start)[0] if start == first else -20
        x_end = at(end)[0] if end == last else WIDTH + 20
        y = top + week * pitch
        body.append(
            f'<path d="M{x_start:.1f} {y:.1f}H{x_end:.1f}" stroke="{TEAL}"'
            f' stroke-width="{radius * 0.9:.1f}"/>'
        )
    for i in range(weeks * 7):
        day = sunday + timedelta(days=i)
        x, y = at(day)
        inside = first <= day <= last
        end = day in (first, last)
        if inside:
            body.append(
                f'<circle cx="{x:.1f}" cy="{y:.1f}"'
                f' r="{radius * (1.2 if end else 1):.1f}"'
                f' fill="{RED if end else WHITE}" stroke="{TEAL}"'
                f' stroke-width="{radius * 0.27:.1f}"/>'
            )
        if numbers:
            ink = WHITE if end else TEAL if inside else "#a8650a"
            size = radius * 0.9
            body.append(
                label(
                    x,
                    y + size * 0.36,
                    str(day.day),
                    size,
                    ink,
                    font="bold",
                    anchor="middle",
                )
            )
    body.append(_footer(TEAL, RED, (TEAL, RED, WHITE)))
    return _svg(YELLOW, "".join(body))


def week_streak_card(title: str, first: date, weeks: int) -> str:
    """Weeks with a ride in a row, as stops on a winding track."""
    note = f"Every week {since(first)}"
    return _svg(
        YELLOW,
        _streak_poster(title, weeks, ("WEEKS", "IN A ROW"), note)
        + winding_track(weeks, YELLOW, TEAL, RED)
        + _footer(TEAL, RED, (TEAL, RED, WHITE)),
    )
