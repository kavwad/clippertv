"""The share images' layout: nothing overlaps, whatever the numbers."""

import math
import xml.etree.ElementTree as ET
from datetime import date

import pytest

from clippertv.config import config
from clippertv.share import cards
from clippertv.share.cards import Slice, System
from clippertv.share.draw import WIDTH, contrast, poster_color, readable_on, to_png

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


def test_day_range_names_only_what_changes():
    october = date(2026, 10, 7)
    assert cards.day_range(october, date(2026, 10, 29)) == "October 7 to 29, 2026"
    assert (
        cards.day_range(october, date(2027, 1, 2))
        == "October 7, 2026 to January 2, 2027"
    )


@pytest.mark.parametrize(
    "svg",
    [
        cards.rides_card(
            "A & B’s <2026>", 1171, ["5 more"], [Slice("X", 1171, "#DF5134")]
        ),
        cards.systems_card("Sam’s Bay Area", [System("BART", "#258BB4", True)]),
        cards.line_card("Muni", "N", "Judah", 512, "rides in 2026", "#F6AF30"),
        cards.day_streak_card("My streak", date(2025, 1, 1), date(2026, 1, 1)),
        cards.week_streak_card("My streak", date(2026, 1, 1), date(2026, 3, 1), 9),
    ],
)
def test_images_render(svg):
    ET.fromstring(svg)
    assert to_png(svg).startswith(PNG)
