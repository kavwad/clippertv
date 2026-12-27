"""The share images' layout: nothing overlaps, whatever the numbers."""

import math
import re
import xml.etree.ElementTree as ET
from datetime import date

import pytest

from clippertv.analytics.routes import PAIR_SYSTEMS, clipper_systems
from clippertv.config import config
from clippertv.share import cards
from clippertv.share.build import system_color
from clippertv.share.cards import Slice, System
from clippertv.share.draw import (
    FONTS,
    HEIGHT,
    WIDTH,
    contrast,
    poster_color,
    readable_on,
    text_width,
    to_png,
)
from clippertv.stations.lines import read_lines

NAMES = {family: font for font, family in FONTS.items()}
LONG_NAME = "Wilhelmina-Alexandra Wu"
PNG = b"\x89PNG\r\n\x1a\n"


@pytest.mark.parametrize("count", [1, 2, 7, 8, 9, 23, 40, 96, 99, 212, 512, 1000, 2600])
def test_track_numbers_never_touch(count):
    track = cards.lay_track(count)
    stops = [*track.numbered, track.last]
    assert track.last.n == count
    for i, a in enumerate(stops):
        assert a.r <= a.x <= WIDTH - a.r
        for b in stops[i + 1 :]:
            assert math.hypot(a.x - b.x, a.y - b.y) >= a.r + b.r


def test_track_counts_off_the_tens():
    assert [s.n for s in cards.lay_track(96).numbered] == [1, *range(10, 91, 10)]


def test_track_has_a_stop_per_ride():
    assert len(cards.lay_track(96).dots) == 96


def test_bar_fills_the_width_and_groups_slivers():
    slices = [Slice("Muni", 300, "#DF5134"), Slice("BART", 60, "#258BB4")]
    slices += [Slice(f"Bus {i}", 1, "#59934F") for i in range(4)]
    placed = cards.bar_slices(slices)
    assert [s.name for s, _ in placed] == ["Muni", "BART", "4 more"]
    assert placed[-1][0].rides == 4
    assert sum(w for _, w in placed) == pytest.approx(WIDTH)


def test_one_sliver_keeps_its_name():
    placed = cards.bar_slices(
        [Slice("Muni", 500, "#DF5134"), Slice("SMART", 1, "#6CA044")]
    )
    assert [s.name for s, _ in placed] == ["Muni", "SMART"]


def test_no_name_or_an_undrawable_one_says_my():
    assert cards.owner("Sam", "2026") == "Sam’s 2026"
    assert cards.owner("Zoë", "2026") == "Zoë’s 2026"
    assert cards.owner(None, "2026") == "My 2026"
    assert cards.owner("さくら", "2026") == "My 2026"


@pytest.mark.parametrize("color", config.transit_categories.color_map.values())
def test_every_agency_color_is_readable_as_a_poster(color):
    background = poster_color(color)
    assert contrast(readable_on(background), background) >= 4.5


@pytest.mark.parametrize(
    "svg",
    [
        cards.rides_card(
            "A & B’s <2026>", 1171, ["5 more"], [Slice("X", 1171, "#DF5134")]
        ),
        cards.systems_card("Sam’s Bay Area", [System("BART", "#258BB4", True)]),
        cards.line_card("Muni", "N", "Judah", 512, "rides in 2026", "#F6AF30"),
        cards.day_streak_card("My streak", date(2025, 1, 1), date(2026, 1, 1)),
        cards.week_streak_card("My streak", date(2026, 1, 1), 9),
        cards.first_card("My race, November 2026", 88, [61, 40, 0]),
        cards.skyline_card(
            "My last 3 months", [(date(2026, m, 1), 400 * (m - 1)) for m in (1, 2, 3)]
        ),
    ],
)
def test_images_render(svg):
    ET.fromstring(svg)
    assert to_png(svg).startswith(PNG)


def _boxes(svg: str) -> list[tuple[str, float, float, float, float]]:
    """(text, left, top, right, bottom) of each upright label's capitals."""
    out = []
    for el in ET.fromstring(svg).iter("{http://www.w3.org/2000/svg}text"):
        turned = re.match(r"rotate\(-90", el.get("transform", ""))
        text, size = el.text or "", float(el.get("font-size", 0))
        spacing = float(el.get("letter-spacing", 0)) / size
        width = text_width(text, NAMES[el.get("font-family", "")], size, spacing)
        x, y = float(el.get("x", 0)), float(el.get("y", 0))
        if turned:
            out.append((text, x - size * 0.72, y - width, x, y))
            continue
        x -= {"start": 0, "middle": width / 2, "end": width}[el.get("text-anchor", "")]
        out.append((text, x, y - size * 0.72, x + width, y))
    return out


def _assert_clear(svg: str) -> None:
    boxes = _boxes(svg)
    for i, (text, left, top, right, bottom) in enumerate(boxes):
        assert left >= 0 and top >= 0 and right <= WIDTH and bottom <= HEIGHT, text
        for other, left2, top2, right2, bottom2 in boxes[i + 1 :]:
            assert (
                min(right, right2) - max(left, left2) <= 1
                or min(bottom, bottom2) - max(top, top2) <= 1
            ), f"{text!r} runs into {other!r}"


@pytest.mark.parametrize("rides", [1, 154, 2600])
def test_every_system_and_line_name_has_its_own_room(rides):
    lines = {(line.operator, line.code, line.name) for line in read_lines()}
    eyebrow = cards.owner(LONG_NAME, "2026")
    wanted = [(eyebrow, s, "82 of 660 docks", system_color(s)) for s in PAIR_SYSTEMS]
    wanted += [(op, code, name, "#DF5134") for op, code, name in lines]
    for top, headline, subtitle, color in wanted:
        svg = cards.line_card(top, headline, subtitle, rides, "rides in 2026", color)
        _assert_clear(svg)
        # The subtitle stays above the track, whose first stop tops out at 609.
        assert all(b[4] < 600 for b in _boxes(svg) if b[0] == subtitle)


@pytest.mark.parametrize("count", [1, 88, 1171, 12345])
def test_other_images_keep_their_text_apart(count):
    owner = cards.owner(LONG_NAME, "all-time rides")
    split = [Slice("SF Bay Ferry", count, "#258BB4"), Slice("Muni", count, "#DF5134")]
    split += [Slice(f"Bus {i}", count // 12 + 1, "#59934F") for i in range(4)]
    _assert_clear(
        cards.rides_card(
            owner, count, ["1,234 more than", "this time in September"], split
        )
    )
    for riders in (2, 7, count + 1):
        race = cards.owner(LONG_NAME, "race, September 2026")
        _assert_clear(cards.first_card(race, count, [0] * (riders - 1)))
    _assert_clear(cards.week_streak_card(owner, date(2020, 9, 30), count))
    months = [(date(2026, m, 1), count // m) for m in range(1, 13)]
    _assert_clear(cards.skyline_card(owner, months))
    systems = [
        System(name, system_color(name), True) for name in sorted(clipper_systems())
    ]
    _assert_clear(cards.systems_card(owner, systems))
    days = min(count, 400)
    last = date.fromordinal(date(2026, 1, 1).toordinal() + days - 1)
    _assert_clear(cards.day_streak_card(owner, date(2026, 1, 1), last))
