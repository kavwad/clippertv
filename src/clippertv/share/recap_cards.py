"""The season recap's cards: a ``Recap`` drawn as 1080x1920 story cards.

The same SVG is the page (``templates/recap.html``) and the image someone
shares. Groups in class ``an`` move in when a card opens; the classes mean
nothing to the image renderer. ``--i`` is a group's turn, about an eighth of a
second each.
"""

from __future__ import annotations

import calendar
import json
import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date
from functools import cache
from pathlib import Path

from clippertv.analytics.recap import Recap, Top, as_far_as
from clippertv.analytics.routes import clipper_systems
from clippertv.config import config
from clippertv.derive.modes import FERRIES
from clippertv.share.build import system_color
from clippertv.share.cards import (
    CAP,
    LIGHT_STRIPES,
    LOOSE,
    YELLOW,
    Slice,
    bar,
    lay_track,
    numbered_stop,
    owner,
    wrap,
)
from clippertv.share.draw import (
    CREAM,
    GOLD,
    INK,
    PAPER,
    RED,
    TEAL,
    WHITE,
    contrast,
    fit,
    label,
    luminance,
    poster_color,
    readable_on,
    text_width,
)

W, H, M = 1080, 1920, 84
IN, R = W - 2 * M, W - M
NAVY, MINT, CORAL = "#0b202b", "#7ad7cb", "#ff7a4d"
SKY, WATER = "#8fdcd0", "#1a747d"
AMBER = "#ffb52e"
ART = Path(__file__).parent / "art"

LIGHT_FOOT = (INK, RED, ("#12474a", "#df4825", "#f5a321"))
DARK_FOOT = (CREAM, CORAL, (MINT, CORAL, GOLD))
GOLD_FOOT = (WHITE, GOLD, (WHITE, WHITE, GOLD))
DARK_STRIPES = (CORAL, GOLD, MINT)


@dataclass(frozen=True)
class Card:
    """A card's drawing, and the colors that carry on past its edges."""

    body: str
    top: str
    bottom: str
    footer: str

    @property
    def dark(self) -> bool:
        """Whether light lettering reads on its top edge."""
        return luminance(self.top) < 0.25

    @property
    def dark_foot(self) -> bool:
        return luminance(self.bottom) < 0.25

    def svg(self) -> str:
        """The image to share, with our name on it."""
        return (
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}"'
            f' viewBox="0 0 {W} {H}">'
            f'<rect width="{W}" height="{H}" fill="{self.top}"/>'
            f"{self.body}{self.footer}</svg>"
        )


def draw_card(recap: Recap, card: str) -> Card:
    return _CARDS[card](recap)


# --- Pieces -------------------------------------------------------------------


@cache
def _art(name: str) -> str:
    return (ART / f"{name}.svg").read_text().strip()


@cache
def _signs() -> dict[str, dict]:
    return json.loads((ART / "signs.json").read_text())


def _place(name: str, x: float, y: float, scale: float) -> str:
    return f'<g transform="translate({x:.1f} {y:.1f}) scale({scale})">{_art(name)}</g>'


def _big(x: float, y: float, text: str, size: float, fill: str, **kwargs) -> str:
    return label(x, y, text, size, fill, spacing=LOOSE, **kwargs)


def _words(x: float, y: float, text: str, size: float, fill: str, **kwargs) -> str:
    """A sentence, shrunk if it has to be to stay inside the margin."""
    kwargs.setdefault("font", "text")
    room = R - x if kwargs.get("anchor") != "end" else x - M
    size = fit(text, kwargs["font"], size, room)
    return label(x, y, text, size, fill, **kwargs)


def _fit(text: str, size: float, width: float) -> float:
    return fit(text, "display", size, width, LOOSE)


def _wide(text: str, size: float) -> float:
    return text_width(text, "display", size, LOOSE)


def _an(turn: float, body: str, how: str = "rise") -> str:
    return f'<g class="an {how}" style="--i:{turn:g}">{body}</g>'


def _eyebrow(text: str, color: str, stripes: Sequence[str]) -> str:
    lines = "".join(
        f'<path d="M{M + 12 - 4.9 * i:.1f} {170 + 12 * i}h112l-2.9 6.6h-112z"'
        f' fill="{c}"/>'
        for i, c in enumerate(stripes)
    )
    size = fit(text.upper(), "mono", 33, IN - 150, 0.12)
    return lines + label(
        M + 150, 199, text.upper(), size, color, font="mono", spacing=0.12
    )


def _footer(ink: str, tv: str, mark: Sequence[str]) -> str:
    c1, c2, c3 = mark
    y = 1812
    return (
        f'<g transform="translate({M},{y - 40}) scale(1.4)" fill="none"'
        ' stroke-width="4">'
        f'<path stroke="{c1}" d="M43 2H18a16 16 0 0 0 0 32h12"/>'
        f'<path stroke="{c2}" d="M40.5 7.5H18a10.5 10.5 0 0 0 0 21h15"/>'
        f'<path stroke="{c3}" d="M38 13H18a5 5 0 0 0 0 10h17.5"/></g>'
        + label(M + 77, y + 2, "Clipper", 49, ink, font="wordmark", spacing=-0.02)
        + label(M + 228, y + 2, "TV", 49, tv, font="wordmark", spacing=-0.02)
        + label(R, y - 2, "clippertv.app", 31, ink, font="bold", anchor="end")
    )


def _card(top: str, body: str, foot: tuple, bottom: str | None = None) -> Card:
    return Card(body, top, bottom or top, _footer(*foot))


def _number(x: float, y: float, n: int, size: float, room: float, fill: str) -> str:
    text = f"{n:,}"
    return _big(x - size * 0.018, y, text, _fit(text, size, room), fill)


def _and(items: Sequence[str]) -> str:
    """'a', 'a and b', 'a, b and c'."""
    *most, last = items
    return f"{', '.join(most)} and {last}" if most else last


def _many(n: int, thing: str) -> str:
    return f"{n:,} {thing}{'' if n == 1 else 's'}"


def _day(day: date) -> str:
    return f"{day:%B} {day.day}"


def _sign(x: float, y: float, w: float, h: float, word: str) -> str:
    """A bus's destination sign, lit."""
    lettering = _signs()[word]
    wide = lettering["width"] / lettering["em"]
    size = min(h * 0.93, (w - h * 0.36) / wide)
    scale = size / lettering["em"]
    # The capitals are 0.7 em high; the last one's right margin isn't seen.
    left = x + (w - wide * size) / 2 + size * 0.04
    return (
        f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{min(22, h * 0.16):.0f}"'
        ' fill="#05090c" stroke="#30434d" stroke-width="7"/>'
        f'<path fill="{AMBER}" transform="translate({left:.1f}'
        f' {y + h / 2 + size * 0.35:.1f}) scale({scale:.4f})"'
        f' d="{lettering["path"]}"/>'
    )


# --- The cards ----------------------------------------------------------------


def _open(r: Recap) -> Card:
    year = str(r.year)
    size = _fit(year, 520, IN + 10)
    body = [
        _place("bay-night", -325, 880, 2.05),
        '<defs><linearGradient id="recap-fade" x1="0" x2="0" y1="0" y2="1">'
        f'<stop offset="0" stop-color="{NAVY}" stop-opacity="0"/>'
        f'<stop offset="1" stop-color="{NAVY}"/></linearGradient></defs>'
        f'<rect y="1560" width="{W}" height="210" fill="url(#recap-fade)"/>'
        f'<rect y="1768" width="{W}" height="{H - 1768}" fill="{NAVY}"/>',
        _eyebrow(owner(r.name, "season recap"), MINT, DARK_STRIPES),
        _an(0, label(M + 2, 318, "Previously on", 66, CREAM, font="text")),
        _an(
            1,
            label(M - 2, 446, "Clipper", 150, CREAM, font="wordmark", spacing=-0.02)
            + label(M + 461, 446, "TV", 150, CORAL, font="wordmark", spacing=-0.02),
        ),
        _an(3, _big(M - 8, 490 + size * CAP, year, size, GOLD)),
    ]
    return _card(NAVY, "".join(body), DARK_FOOT)


def _rides(r: Recap) -> Card:
    top, height = 1060, 600
    bands = "".join(
        f'<rect x="300" y="{y}" width="800" height="{h}" fill="{c}"/>'
        for y, h, c in (
            (600, 205, "#fbb43d"),
            (804, 121, "#fa9131"),
            (924, 86, "#f77232"),
            (1009, 90, "#e6492b"),
        )
    )
    sun = (
        '<defs><clipPath id="recap-sun"><circle cx="735" cy="990" r="330"/></clipPath>'
        f'<clipPath id="recap-sky"><rect width="{W}" height="{top}"/></clipPath>'
        '<linearGradient id="recap-dusk" x1="0" y1="0" x2="0" y2="1">'
        '<stop offset="0" stop-color="#5c1408" stop-opacity="0"/>'
        '<stop offset="1" stop-color="#4a0f08" stop-opacity=".4"/>'
        "</linearGradient></defs>"
        '<g clip-path="url(#recap-sky)"><g class="an sunup">'
        f'<g clip-path="url(#recap-sun)">{bands}<path fill="{PAPER}" d="M380 804l360'
        "-8 100 5-100 9zM640 926l250-9 220 5-210 9zM330 1010l330-8 140 6-170"
        ' 7z"/></g></g></g>'
        '<rect x="300" y="975" width="800" height="85" fill="url(#recap-dusk)"'
        ' clip-path="url(#recap-sun)"/>'
    )
    body = [
        _eyebrow(owner(r.name, str(r.year)), "#12474a", LIGHT_STRIPES),
        sun,
        _an(0, _number(M, 560, r.rides, 440, IN, TEAL)),
        _an(1, _big(M - 2, 736, "RIDES", 196, RED)),
    ]
    if r.bikes:
        plus = ("Plus", _many(r.bikes, "Lyft Bike ride"))
        size = min(fit(line, "text", 36, 300) for line in plus)
        body.append(
            _an(
                2,
                "".join(
                    label(M, 806 + i * 46, line, size, INK, font="text")
                    for i, line in enumerate(plus)
                ),
            )
        )
    slices = [Slice(op, n, system_color(op)) for op, n in r.by_system.items()]
    body.append(_an(2, bar(slices, top, height, M, 1.35), "up"))
    return _card(PAPER, "".join(body), LIGHT_FOOT)


def _days_words(r: Recap) -> str:
    """'days on transit', or for someone who only rides bikes, 'days riding'."""
    days = "day" if len(r.days) == 1 else "days"
    return f"{days} {'on transit' if r.systems else 'riding'}"


def _days(r: Recap) -> Card:
    count = f"{len(r.days):,}"
    x = M + _wide(count, 370) + 30
    first = "DAY" if len(r.days) == 1 else "DAYS"
    second = f"OF {366 if calendar.isleap(r.year) else 365}"
    size = min(132, _fit(first, 132, R - x))
    body = [
        _eyebrow(_days_words(r), TEAL, (RED, WHITE, TEAL)),
        _an(0, _big(M - 8, 520, count, 370, TEAL)),
        _an(1, _big(x, 392, first, size, RED) + _big(x, 520, second, size, RED)),
    ]
    x0, dx, y0, dy = 158, 28.1, 640, 84
    most = max(r.days.values())
    record = sorted(day for day, n in r.days.items() if n == most)
    flagged = most >= 3 and len(record) <= 3
    for month in range(1, 13):
        y = y0 + (month - 1) * dy
        days = calendar.monthrange(r.year, month)[1]
        end = days
        if r.through < date(r.year, month, days):
            end = r.through.day if r.through.month == month else 0
        end = max([end, *(d.day for d in r.days if d.month == month)])
        row = label(M, y + 9, calendar.month_abbr[month][0], 28, TEAL, font="mono")
        if end:
            row += (
                f'<path class="draw" pathLength="1" d="M{x0} {y}'
                f'H{x0 + max(end - 1, 0.1) * dx:.1f}" stroke="{TEAL}"'
                ' stroke-width="11" stroke-linecap="round"/>'
            )
        records = ""  # on top of the days beside them
        for day in range(1, end + 1):
            rides = r.days.get(date(r.year, month, day), 0)
            cx = x0 + (day - 1) * dx
            if rides == most and flagged:
                records += (
                    f'<circle cx="{cx:.1f}" cy="{y}" r="20" fill="{RED}"'
                    f' stroke="{TEAL}" stroke-width="5"/>'
                    + _big(
                        cx,
                        y + 10,
                        str(rides),
                        _fit(str(rides), 28, 30),
                        WHITE,
                        anchor="middle",
                    )
                )
            elif rides:
                row += (
                    f'<circle cx="{cx:.1f}" cy="{y}" r="10.5" fill="{WHITE}"'
                    f' stroke="{TEAL}" stroke-width="5"/>'
                )
        body.append(_an(2 + month * 0.5, row + records, "fade"))
    notes = []
    if most >= 3:
        when = [_day(day) for day in record]
        if len(record) == 1:
            notes.append(f"Your biggest day was {when[0]}, with {most} rides.")
        elif len(record) <= 3:
            notes.append(f"You rode {most} times on {_and(when)}.")
        else:
            notes.append(f"On {len(record)} different days, you rode {most} times.")
    weekday = _favorite_weekday(r)
    if weekday:
        notes.append(f"{weekday} was your busiest day of the week.")
    if notes:
        body.append(
            _an(
                9,
                "".join(
                    _words(
                        M, 1666 + i * 50, note, 38, TEAL, font="text" if i else "bold"
                    )
                    for i, note in enumerate(notes)
                ),
            )
        )
    return _card(YELLOW, "".join(body), (TEAL, RED, (TEAL, RED, WHITE)))


def _favorite_weekday(r: Recap) -> str | None:
    """The day of the week with the most rides, unless two tie."""
    counts = [0] * 7
    for day, rides in r.days.items():
        counts[day.weekday()] += rides
    best = max(counts)
    return (
        calendar.day_name[counts.index(best)]
        if counts.count(best) == 1 and best >= 5
        else None
    )


_NUMBERS = ("ONE", "TWO", "THREE", "FOUR", "FIVE", "SIX", "SEVEN", "EIGHT", "NINE")
_NUMBERS += ("TEN", "ELEVEN", "TWELVE")


def _months(r: Recap) -> Card:
    ground, roof = 1650, 830
    most = max(r.months)
    best = [calendar.month_name[i + 1] for i, n in enumerate(r.months) if n == most]
    rides = _many(most, "ride")
    if len(best) == 1:
        lines, note = [best[0].upper()], f"Your busiest month, with {rides}"
    elif len(best) == 2:
        lines = [f"{best[0].upper()} AND", best[1].upper()]
        note = f"Your busiest months, {rides} each"
    else:
        lines = [f"{_NUMBERS[len(best) - 1]}-WAY", "TIE"]
        note = f"{_and(best)}, {rides} each" if len(best) <= 4 else f"{rides} each"
    size = min(_fit(line, 200 if len(lines) == 2 else 330, IN) for line in lines)
    baselines = [410, 590] if len(lines) == 2 else [560]
    body = [
        '<circle class="an sunup" cx="760" cy="1010" r="430" fill="#fbb43d"/>',
        _eyebrow("Month by month", TEAL, (RED, CREAM, TEAL)),
        _an(
            0,
            "".join(
                _big(M - 4, y, line, size, color)
                for y, line, color in zip(baselines, lines, (TEAL, WHITE), strict=False)
            ),
        ),
        _an(1, _words(M, 660, note, 40, TEAL, font="bold")),
    ]
    slot, lobby = W / 12, 70
    # As few windows to a floor as keeps the tallest under 20 floors.
    across = next((n for n in (2, 3, 4) if most <= n * 20), 4)
    each = max(1, math.ceil(most / (across * 20)))  # rides to a window
    floors = max(math.ceil(most / each / across), 6)
    pitch = (ground - roof - lobby - 18) / floors
    width, side = slot - 7, 13
    pane = (width - 2 * side) / (across + (across - 1) * 0.35)
    for i, n in enumerate(r.months):
        x = i * slot + 3.5
        lit = math.ceil(n / each)
        height = lobby + (18 + math.ceil(lit / across) * pitch if lit else 0)
        hot = n == most
        building = (
            f'<rect x="{x:.1f}" y="{ground - height:.1f}" width="{width:.1f}"'
            f' height="{height + 2:.1f}" fill="{TEAL}"/>'
        )
        for window in range(lit):
            floor, col = divmod(window, across)
            building += (
                f'<rect x="{x + side + col * pane * 1.35:.1f}"'
                f' y="{ground - lobby - (floor + 1) * pitch:.1f}"'
                f' width="{pane:.1f}" height="{pitch * 0.62:.1f}" rx="2"'
                f' fill="{CREAM if hot else "#ffc85c"}"/>'
            )
        middle = x + width / 2
        building += _big(
            middle,
            ground - height - 18,
            f"{n:,}",
            _fit(f"{n:,}", 58, width - 4),
            WHITE if hot else TEAL,
            anchor="middle",
        ) + label(
            middle,
            ground - 22,
            calendar.month_abbr[i + 1][0],
            30,
            "#a6ded7",
            font="mono",
            anchor="middle",
        )
        body.append(_an(1 + i * 0.35, building, "up"))
    body.append(f'<rect y="{ground}" width="{W}" height="{H - ground}" fill="{NAVY}"/>')
    return _card("#fa9131", "".join(body), GOLD_FOOT, NAVY)


def _top_color(top: Top) -> str:
    return (
        config.transit_categories.get_color(top.category)
        if top.code
        else system_color(top.system)
    )


def _two_lines(name: str, size: float, room: float) -> tuple[list[str], float]:
    """A line's name on one line or two, with no dash left at the break. It can
    break after a slash too: VAN NESS/ and MISSION, not VAN and NESS/MISSION."""
    if _fit(name, size, room) < size:
        name = name.replace("/", "/ ")
    lines, size = wrap(name, size, room)
    lines = [line.replace("/ ", "/") for line in lines]
    return [line.removeprefix("- ").removesuffix(" -") for line in lines], size


def _line(r: Recap) -> Card:
    top = r.top
    background = poster_color(_top_color(top))
    ink = readable_on(background)
    light = ink == INK
    soft, accent = (INK, INK) if light else (CREAM, GOLD)
    number = f"{top.rides:,}"
    number_size = _fit(number, 260, 330)
    head = (top.code or top.system).upper()
    room = IN - _wide(number, number_size) - 50
    size = _fit(head, 640 if top.code else 330, room)
    if size < 170:
        # A long name gets the full width, under the number.
        size = _fit(head, 330, IN)
        y = 600 + size * CAP
    else:
        y = max(260 + size * CAP, 480)
    body = [
        _eyebrow("Most-ridden line" if top.code else "Most ridden", soft, (soft,) * 3),
        _an(0, _big(M - size * 0.02, y, head, size, ink)),
        _an(
            1,
            _big(R, 480, number, number_size, accent, anchor="end")
            + label(
                R,
                545,
                "ride" if top.rides == 1 else "rides",
                46,
                soft,
                font="text",
                anchor="end",
            ),
        ),
    ]
    if top.code:
        body.append(_an(2, _words(M, y + 84, top.system, 46, soft)))
        if top.name:
            lines, name_size = _two_lines(top.name.upper(), 104, IN)
            if len(lines) > 1:  # and clear of the track
                name_size = min(name_size, 84, (912 - y) / 1.6)
            body.append(
                _an(
                    2,
                    "".join(
                        _big(
                            M - 2,
                            y + 108 + (i + 1) * name_size * 0.9 - name_size * 0.2,
                            line,
                            name_size,
                            ink,
                        )
                        for i, line in enumerate(lines)
                    ),
                )
            )
    track = WHITE if light else CREAM
    laid = lay_track(top.rides, 1080, 1600)
    body.append(
        f'<path class="draw slow" pathLength="1" d="{laid.path}" fill="none"'
        f' stroke="{track}" stroke-width="{laid.width:.1f}"/>'
    )
    # Ten waves of dots rather than hundreds of separate animations.
    wave = max(1, math.ceil(len(laid.dots) / 10))
    for i in range(0, len(laid.dots), wave):
        dots = "".join(
            f'<circle cx="{x:.1f}" cy="{dot_y:.1f}" r="{laid.width * 0.26:.1f}"/>'
            for x, dot_y in laid.dots[i : i + wave]
        )
        turn = 2 + i / len(laid.dots) * 7
        body.append(_an(turn, f'<g fill="{background}">{dots}</g>', "fade"))
    dark = background if luminance(background) < 0.3 else INK
    for stop in laid.numbered:
        turn = 2 + stop.n / top.rides * 7
        body.append(_an(turn, numbered_stop(stop, WHITE, dark, background, 6), "pop"))
    last = numbered_stop(laid.last, accent, readable_on(accent), background, 9)
    body.append(_an(9, last, "pop"))
    return _card(background, "".join(body), (ink, accent, (ink, ink, accent)))


def _systems(r: Recap) -> Card:
    every = sorted(clipper_systems(), key=str.lower)
    order = r.systems + [s for s in every if s not in r.systems]
    left = len(every) - len(r.systems)
    count = str(len(r.systems))
    x = M + _wide(count, 440) + 40
    words = ("TRANSIT", "SYSTEM" if count == "1" else "SYSTEMS")
    size = min(_fit(word, 178, R - x) for word in words)
    body = [
        _eyebrow("Around the Bay", "#12474a", LIGHT_STRIPES),
        _an(0, _big(M - 6, 560, count, 440, RED)),
        _an(
            1,
            _big(x, 560 - size * 0.945, words[0], size, TEAL)
            + _big(x, 560, words[1], size, TEAL),
        ),
        _an(
            2,
            _words(
                M,
                650,
                f"{left} left to ride" if left else "Every one that takes Clipper!",
                44,
                INK,
            ),
        ),
    ]
    gap, columns = 14, 3
    rows = math.ceil(len(order) / columns)
    top, bottom = 706, 1634
    wide = (IN - gap * (columns - 1)) / columns
    high = min(102, (bottom - top - gap * (rows - 1)) / rows)
    for i, system in enumerate(order):
        tile_x = M + (i % columns) * (wide + gap)
        y = top + (i // columns) * (high + gap)
        on = system in r.systems
        color = system_color(system)
        look = (
            f'fill="{color}"' if on else 'fill="none" stroke="#c5cabb" stroke-width="3"'
        )
        name = system.upper()
        tile = (
            f'<rect x="{tile_x + 1.5:.1f}" y="{y + 1.5:.1f}" rx="9"'
            f' width="{wide - 3:.1f}" height="{high - 3:.1f}" {look}/>'
            + _big(
                tile_x + 20,
                y + high - 24,
                name,
                _fit(name, 44, wide - 48),
                readable_on(color) if on else "#6f7f79",
            )
        )
        if system in r.new_systems:
            tile += (
                f'<rect x="{tile_x + wide - 92:.1f}" y="{y - 14:.1f}" width="82"'
                f' height="40" rx="6" fill="{GOLD}"/>'
                + _big(tile_x + wide - 51, y + 17, "NEW", 32, INK, anchor="middle")
            )
        body.append(_an(2 + i * 0.25 if on else 4, tile, "pop" if on else "fade"))
    if new := _new_places(r):
        body.append(_an(6, _words(M, 1690, new, 38, INK, font="bold")))
    return _card(PAPER, "".join(body), LIGHT_FOOT)


def _new_places(r: Recap) -> str:
    """The lines and stations ridden for the first time this year."""
    start = "Also new to you: " if r.new_systems else "New to you: "
    stations = [_many(r.new_stations, "station")] if r.new_stations else []
    if not r.new_lines and not stations:
        return ""
    named = [f"{op} {code}" for op, code in r.new_lines]
    if len({op for op, _ in r.new_lines}) == 1:
        named = [named[0], *(code for _, code in r.new_lines[1:])]
    text = start + _and([*named, *stations])
    if text_width(text, "bold", 33) <= IN:
        return text
    return start + _and([_many(len(r.new_lines), "line"), *stations])


def _miles(r: Recap) -> Card:
    trains = [(op, r.miles[op]) for op in ("BART", "Caltrain") if op in r.miles]
    ferries = {op: n for op, n in r.miles.items() if op in FERRIES}
    number = f"{r.total_miles:,}"
    size = _fit(number, 370, 660)
    x = M + _wide(number, size) + 34
    text = 622 if "," in number else 606  # clear of the comma
    body = [
        _eyebrow("Trains and ferries", TEAL, (RED, WHITE, TEAL)),
        _an(0, _big(M - 6, 520, number, size, TEAL)),
        _an(1, _big(x, 520, "MILES", _fit("MILES", 170, R - x), RED)),
        _an(
            2,
            "".join(
                _words(M, text + i * 54, line, 42, INK, font="bold")
                for i, line in enumerate(as_far_as(r.total_miles))
            ),
        ),
    ]

    def miles(y: float, name: str, n: float, color: str) -> str:
        far = f"{round(n):,} {'MILE' if round(n) == 1 else 'MILES'}"
        return _big(M, y, name, 58, color) + _big(R, y, far, 58, color, anchor="end")

    lengths = {"BART": (239, 4.6, W - 60), "Caltrain": (251, 4.0, W - 230)}
    for i, (op, n) in enumerate(trains):
        y = (880, 1200)[i] if len(trains) == 2 else 1060
        length, scale, front = lengths[op]
        ties = "".join(
            f'<rect x="{k * 54 + 10}" y="{y + 9}" width="26" height="9"/>'
            for k in range(20)
        )
        body.append(
            f'<g fill="{TEAL}"><rect y="{y}" width="{W}" height="9"/>{ties}</g>'
            + _an(
                2 + i,
                _place(op.lower(), front - length * scale, y + 1, scale),
                "train",
            )
            + _an(3 + i, miles(y + 82, op.upper(), n, TEAL))
        )
    body.append(
        f'<rect y="1500" width="{W}" height="{H - 1500}" fill="{WATER}"/>'
        '<path fill="#469c9d" d="M0 1500h1080v12l-300 10-220-6-300 9-260-8zM60 1552l320'
        '-6 180 6-190 7zM640 1580l260-6 180 5v6l-170 3z"/>'
    )
    if ferries:
        # With no train above it, the ferry has the whole bay.
        scale = 1.75 if trains else 2.9
        x = 330 if trains else 130
        body.append(
            _an(
                4,
                f'<g class="bob">{_place("ferry", x, 1536, scale)}</g>',
                "train",
            )
        )
        if trains:
            body.append(
                f'<path fill="{SKY}" opacity=".9" d="M270 1540l200-7 330 5 190-3-90 9'
                '-280 6-250-4z"/>'
            )
        name = next(iter(ferries)).upper() if len(ferries) == 1 else "FERRIES"
        body.append(_an(5, miles(1640, name, sum(ferries.values()), CREAM)))
    counted = _and([*(op for op, _ in trains), *ferries])
    body.append(_words(M, 1704, f"Calculated for {counted}", 31, CREAM))
    return _card(SKY, "".join(body), GOLD_FOOT, WATER)


def _stars() -> str:
    """A few, always in the same places."""
    return "".join(
        f'<circle cx="{(i * 617) % 1040 + 20}" cy="{y}" r="{1.6 + i * 7 % 5 / 2}"'
        ' fill="#ffe5a6" opacity=".7"/>'
        for i in range(40)
        for y in [
            (i * i * 53) % 130 + 24 if i % 3 else (i * i * 31) % 90 + 1010,
        ]
    )


def _type(r: Recap) -> Card:
    kind = r.kind
    headline = kind.headline.upper()
    base, top = 1500, 1100
    body = [
        _stars(),
        _eyebrow("Your rider sign", MINT, DARK_STRIPES),
        _an(0, _sign(M, 290, IN, 430, kind.sign), "pop"),
        _an(2, _big(M - 2, 890, headline, _fit(headline, 190, IN), CREAM)),
        _an(3, _words(M, 968, kind.detail, 38, MINT)),
    ]
    most = max((b.rides for b in kind.bars), default=0) or 1
    slot = IN / len(kind.bars)
    gap = 6 if len(kind.bars) > 12 else 12
    for i, b in enumerate(kind.bars):
        x = M + i * slot + gap / 2
        height = 8 + b.rides / most * (base - top)
        lit = height if b.lit == b.rides and b.rides else b.lit / most * (base - top)
        shape = "".join(
            f'<rect x="{x:.1f}" y="{base - h:.1f}" width="{slot - gap:.1f}"'
            f' height="{h:.1f}" rx="4" fill="{c}"/>'
            for h, c in ((height, "#2f5263"), (lit, GOLD))
            if h
        )
        body.append(_an(3 + i * 4 / len(kind.bars), shape, "up"))
        if b.label:
            body.append(
                label(
                    x + (slot - gap) / 2,
                    base + 48,
                    b.label,
                    30,
                    MINT,
                    font="mono",
                    anchor="middle",
                )
            )
    body.append(
        _an(
            8,
            "".join(
                _words(M, 1652 + i * 54, line, 42, CREAM, font="bold")
                for i, line in enumerate(kind.note)
            ),
        )
    )
    return _card(NAVY, "".join(body), DARK_FOOT)


_BILL_LINES = 9


def _bill(r: Recap) -> Card:
    bill = r.bill
    assert bill is not None
    lines = bill.lines
    if len(lines) > _BILL_LINES:
        rest = lines[_BILL_LINES - 1 :]
        more = (
            f"{len(rest)} more",
            sum(n or 0 for _, n, _ in rest) or None,
            sum(cost for _, _, cost in rest),
        )
        lines = [*lines[: _BILL_LINES - 1], more]
    x, wide = 130, W - 260
    left, right = x + 56, x + wide - 56
    y = 0.0

    def row(name: str, amount: str) -> str:
        return label(left, y, name, 34, INK, font="mono") + label(
            right, y, amount, 34, INK, font="mono", anchor="end"
        )

    def rule(at: float) -> str:
        return (
            f'<path d="M{left} {at}H{right}" stroke="{INK}" stroke-width="3"'
            ' stroke-dasharray="12 10"/>'
        )

    dates = str(r.year)
    if r.through < date(r.year, 12, 31):
        dates = f"January 1 to {_day(r.through)}, {r.year}"
    paper = [
        _big(W / 2, 140, "CLIPPERTV", 96, INK, anchor="middle"),
        label(
            W / 2,
            196,
            dates,
            fit(dates, "mono", 31, right - left),
            INK,
            font="mono",
            anchor="middle",
        ),
        rule(240),
    ]
    y = 306
    counts = [f"{n:,}" for _, n, _ in lines if n is not None]
    column = max((text_width(c, "mono", 34) for c in counts), default=0)
    for name, n, cost in lines:
        if n is not None:
            paper.append(
                label(left + column, y, f"{n:,}", 34, INK, font="mono", anchor="end")
            )
        name_x = left + column + (22 if column else 0)
        paper.append(label(name_x, y, name, 34, INK, font="mono"))
        paper.append(
            label(right, y, f"{cost:,.2f}", 34, INK, font="mono", anchor="end")
        )
        y += 58
    paper.append(rule(y - 14))
    y += 110
    total = f"${bill.total:,.2f}"
    size = min(110, 110 * (right - left - 40) / _wide(f"TOTAL{total}", 110))
    paper.append(_big(left, y, "TOTAL", size, INK))
    paper.append(_big(right, y, total, size, RED, anchor="end"))
    y += 80
    paper.append(row("Per ride", f"{bill.total / r.rides:,.2f}"))
    y += 40
    paper.append(rule(y))
    saved = round(bill.savings.saved)
    if saved >= 1:
        y += 100
        words = f"YOU SAVED ${saved:,}"
        paper.append(
            f'<rect x="{left - 10}" y="{y - 78}" width="{right - left + 20}"'
            f' height="190" rx="10" fill="{GOLD}"/>'
            + _big(left + 20, y + 18, words, _fit(words, 86, right - left - 40), INK)
            + label(left + 22, y + 78, _transfers(bill.savings), 33, INK, font="text")
        )
        y += 190
    else:
        y += 90
    paper.append(
        label(
            W / 2,
            y,
            "THANK YOU FOR RIDING",
            34,
            INK,
            font="mono",
            anchor="middle",
            spacing=0.08,
        )
    )
    height = y + 90
    top = max(256, 256 + (1420 - height) / 2)
    teeth = 41
    zigzag = "".join(
        f"l{-wide / teeth / 2:.2f} {'-' if k % 2 else ''}18" for k in range(teeth * 2)
    )
    receipt = (
        f'<g transform="translate(0 {top:.0f})">'
        f'<path d="M{x + 14} 16h{wide}v{height}h{-wide}z" fill="#5c1408"'
        f' opacity=".35"/><path d="M{x} 0h{wide}v{height}{zigzag}z" fill="{WHITE}"/>'
        + "".join(paper)
        + "</g>"
    )
    body = _an(0, receipt, "print") + _eyebrow("The bill", CREAM, (CREAM, GOLD, CREAM))
    return _card(RED, body, GOLD_FOOT)


def _transfers(savings) -> str:
    kinds = [w for w, n in (("free", savings.free), ("cheaper", savings.reduced)) if n]
    return f"on {savings.count:,} {' and '.join(kinds)} " + (
        "transfer" if savings.count == 1 else "transfers"
    )


_PLACES = ("FIRST", "SECOND", "THIRD", "FOURTH", "FIFTH", "SIXTH", "SEVENTH")
_MAX_LANES = 6
RIVAL_GOLD = "#FDB813"  # one of the friends' colors (web/rider_colors.py)


def _lifted(color: str) -> str:
    """A friend's color, lightened until it shows on the race's dark card."""
    parts = [int(color[i : i + 2], 16) for i in (1, 3, 5)]
    while contrast(TEAL, color) < 3.6:
        parts = [c + (255 - c) // 10 + 1 for c in parts]
        color = "#{:02x}{:02x}{:02x}".format(*parts)
    return color


def _race(r: Recap) -> Card:
    race = r.race
    assert race is not None
    place = int("".join(c for c in race.place if c.isdigit()))
    word = _PLACES[place - 1] if place <= len(_PLACES) else race.place.upper()
    size = _fit(word, 250, IN)
    body = [
        _eyebrow("The race", MINT, DARK_STRIPES),
        _an(
            0,
            _big(M - 4, 430, word, size, GOLD) + _big(M - 2, 610, "PLACE", 200, CREAM),
        ),
        _an(1, _words(M, 690, _result(r), 44, CREAM)),
    ]
    lanes = race.rows[:_MAX_LANES]
    if not any(row.me for row in lanes):
        lanes = [*lanes[:-1], next(row for row in race.rows if row.me)]
    most = max(row.rides for row in race.rows) or 1
    pitch = min(190, 800 / (len(lanes) - 1))
    # A name and a count, each to its margin, over a line as long as the count.
    start, finish = M + 8, R - 8
    for i, row in enumerate(lanes):
        y = 850 + i * pitch
        end = start + (finish - start) * row.rides / most
        # Gold is the rider's own.
        theirs = MINT if row.color == RIVAL_GOLD else _lifted(row.color)
        color, ink = (GOLD, GOLD) if row.me else (theirs, CREAM)
        rides = f"{row.rides:,}"
        room = IN - _wide(rides, 64) - 40
        name = "YOU" if row.me else row.name.upper()
        rail = f'<path d="M{start} {y + 36:.0f}H'
        ends = 'stroke-width="16" stroke-linecap="round"/>'
        body.append(
            _an(
                2 + i * 0.6,
                _big(M - 2, y, name, _fit(name, 64, room), ink)
                + _big(R, y, rides, 64, ink, anchor="end"),
            )
            + f'{rail}{finish}" stroke="#1d4a50" {ends}'
            + rail.replace("<path", '<path class="draw slow" pathLength="1"')
            + f'{end:.0f}" stroke="{color}" {ends}'
        )
    return _card(TEAL, "".join(body), DARK_FOOT)


def _result(r: Recap) -> str:
    """How the rider finished, against whoever is next to them."""
    race = r.race
    assert race is not None
    me = next(row for row in race.rows if row.me)
    others = [row for row in race.rows if not row.me]
    tied = [row for row in others if row.rides == me.rides]
    if tied:
        return f"You and {_and([row.name for row in tied][:2])} tied."
    ahead = [row for row in others if row.rides > me.rides]
    if ahead:
        rival = min(ahead, key=lambda row: row.rides)
        by = _many(rival.rides - me.rides, "ride")
        if race.live:
            return f"{rival.name} is ahead of you by {by}."
        return f"{rival.name} beat you by {by}."
    rival = max(others, key=lambda row: row.rides)
    by = _many(me.rides - rival.rides, "ride")
    return (
        f"You’re ahead of {rival.name} by {by}."
        if race.live
        else (f"You beat {rival.name} by {by}.")
    )


def _tile_name(top: Top, room: float) -> tuple[list[str], float]:
    """A line's name for the summary's tile: on one line or two, without its
    last stops if it lists too many, or else whose line it is."""
    stops = (top.name or top.system).upper().split(" - ")
    while stops:
        name = " - ".join(stops)
        if (size := _fit(name, 60, room)) >= 40:
            return [name], size
        lines, size = _two_lines(name, 44, room)
        if size >= 32:
            return lines, size
        stops.pop()
    return wrap(top.system.upper(), 44, room)


def _end(r: Recap) -> Card:
    numbers = [
        (r.rides, "ride" if r.rides == 1 else "rides"),
        (len(r.days), _days_words(r)),
    ]
    if r.systems:
        n = len(r.systems)
        numbers.append((n, "transit system" if n == 1 else "transit systems"))
    if "miles" in r.cards():
        numbers.append((r.total_miles, "train and ferry miles"))
    if len(numbers) < 4 and r.lines > 1:
        numbers.append((r.lines, "different lines"))
    if len(numbers) < 4 and r.days:
        numbers.append((max(r.days.values()), "rides in a day, at most"))
    second = M + 470
    colors = (TEAL, RED, RED, TEAL)
    body = [
        _place("bay-day", -290, 962, 1.8),
        _eyebrow(owner(r.name, str(r.year)), "#12474a", LIGHT_STRIPES),
    ]
    for i, ((n, words), color) in enumerate(zip(numbers, colors, strict=False)):
        x, y = (second if i % 2 else M), 392 + i // 2 * 256
        body.append(
            _an(
                i,
                # A comma hangs below the line, toward the words.
                _number(x, y - (16 if n > 999 else 0), n, 215, 330, color)
                + label(x, y + 50, words, 38, INK, font="text"),
            )
        )
    # Two tiles, captioned like the numbers above them.
    y, high = 752, 116
    top, wide = r.top, second - M - 34
    color = poster_color(_top_color(top))
    ink = readable_on(color)
    tile = (
        f'<rect x="{M}" y="{y}" width="{wide}" height="{high}" rx="14" fill="{color}"/>'
    )
    middle = y + high / 2
    if top.code and _wide(top.code, 104) <= 200:
        tile += _big(M + 26, middle + 52 * CAP, top.code, 104, ink)
        name_x = M + 26 + _wide(top.code, 104) + 24
        lines, size = _tile_name(top, M + wide - 28 - name_x)
        for i, line in enumerate(lines):
            drop = (i - (len(lines) - 1) / 2) * size * 0.95
            tile += _big(name_x, middle + drop + size * CAP / 2, line, size, ink)
    else:
        name = (top.code or top.system).upper()
        size = _fit(name, 100, wide - 56)
        tile += _big(M + 26, middle + size * CAP / 2, name, size, ink)
    caption = "most-ridden line" if top.code else "most ridden"
    body.append(_an(4, tile + label(M, y + high + 46, caption, 38, INK, font="text")))
    body.append(
        _an(
            5,
            _sign(second, y + 3, R - second, high - 6, r.kind.sign)
            + label(second, y + high + 46, "rider sign", 38, INK, font="text"),
        )
    )
    return _card(PAPER, "".join(body), LIGHT_FOOT)


_CARDS: dict[str, Callable[[Recap], Card]] = {
    "open": _open,
    "rides": _rides,
    "days": _days,
    "months": _months,
    "line": _line,
    "systems": _systems,
    "miles": _miles,
    "type": _type,
    "bill": _bill,
    "race": _race,
    "end": _end,
}
