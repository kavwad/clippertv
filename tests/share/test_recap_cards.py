"""Every recap card draws, with its words clear of each other."""

import dataclasses
import re
import xml.etree.ElementTree as ET
from datetime import date, timedelta

import pytest

from clippertv.analytics.recap import (
    CARDS,
    SHAREABLE,
    SIGNS,
    Bar,
    Bill,
    Recap,
    Top,
    TransitType,
)
from clippertv.analytics.routes import clipper_systems
from clippertv.analytics.standings import Row, Standing
from clippertv.analytics.transfers import TransferSavings
from clippertv.share import recap_cards
from clippertv.share.draw import contrast, text_width, to_png
from clippertv.share.recap_cards import draw_card
from clippertv.stations.lines import read_lines
from clippertv.web.rider_colors import PICKED, rider_color
from tests.share.test_cards import LONG_NAME, _boxes

EVERY = sorted(clipper_systems())
SVG = "{http://www.w3.org/2000/svg}"


def _race(size: int, me: int) -> Standing:
    rows = [
        Row(
            "Maximiliana" if i != me else "You",
            rider_color(0 if i == me else i + (i < me)),
            12_345 - 1000 * i,
            f"{i + 1}{('st', 'nd', 'rd')[i] if i < 3 else 'th'}",
            1.0,
            i == me,
        )
        for i in range(size)
    ]
    return Standing("2026", True, rows, rows[me].place, "", [])


def _type(sign: str, bars: int = 24) -> TransitType:
    return TransitType(
        sign,
        "You live for the weekend",
        "More than three quarters of your rides were on a Saturday or Sunday.",
        [Bar("noon" if i == 8 else "", 10, 5) for i in range(bars)],
        ("Your latest: 12:03 am on September 25,", "on the 8BX Bayshore B Express."),
    )


SAVED = TransferSavings(1200, 300, 4321.0)
BUSY = Recap(
    year=2026,
    name=LONG_NAME,
    through=date(2026, 12, 31),
    rides=12_345,
    bikes=1234,
    by_system={s: 600 - 20 * i for i, s in enumerate(EVERY)},
    days={date(2026, 1, 1) + timedelta(days=i): 1 + i % 19 for i in range(365)},
    months=[1000 + i for i in range(12)],
    top=Top("AC Transit", "AC Transit", "NL", "Transbay Terminal Eastmont", 2600),
    systems=EVERY,
    new_systems=frozenset(EVERY),
    new_lines=[("Muni", str(i)) for i in range(40)],
    new_stations=48,
    lines=60,
    miles={"BART": 11_111.0, "Caltrain": 2222.0, "SF Bay Ferry": 333.0},
    kind=_type("OWL"),
    bill=Bill([(s, 1234, 1234.5) for s in EVERY], 28_393.5, SAVED),
    race=_race(9, 7),
)
QUIET = dataclasses.replace(
    BUSY,
    name=None,
    through=date(2026, 3, 9),
    rides=10,
    bikes=1,
    by_system={"SMART": 10},
    days={date(2026, 1, 5): 10},
    months=[4, 0, 4],
    top=Top("Sonoma County Transit", "Sonoma County Transit", None, "", 10),
    systems=["SMART"],
    new_systems=frozenset(),
    new_lines=[],
    new_stations=0,
    lines=1,
    miles={"Golden Gate Ferry": 51.0},
    kind=_type("REGULAR", bars=7),
    bill=Bill([("SMART", 10, 9.0)], 9.0, TransferSavings(0, 0, 0.0)),
    race=_race(2, 0),
)


def _clear(svg: str) -> None:
    """No words off the card, or on top of each other."""
    root = ET.fromstring(svg)
    # The bill is printed on a receipt that's moved into place as one piece.
    for group in root.iter(f"{SVG}g"):
        moved = re.fullmatch(r"translate\(0 (\d+)\)", group.get("transform", ""))
        for text in group.iter(f"{SVG}text") if moved else ():
            text.set("y", str(float(text.get("y", 0)) + int(moved.group(1))))
    boxes = _boxes(ET.tostring(root, encoding="unicode"))
    for i, (text, left, top, right, bottom) in enumerate(boxes):
        assert left >= 0 and top >= 0 and right <= 1081 and bottom <= 1920, text
        for other, left2, top2, right2, bottom2 in boxes[i + 1 :]:
            assert (
                min(right, right2) - max(left, left2) <= 1
                or min(bottom, bottom2) - max(top, top2) <= 1
            ), f"{text!r} runs into {other!r}"


@pytest.mark.parametrize("card", CARDS)
@pytest.mark.parametrize("recap", [BUSY, QUIET], ids=["busy", "quiet"])
def test_every_card_keeps_its_words_apart(recap, card):
    svg = draw_card(recap, card).svg()
    _clear(svg)
    assert to_png(svg).startswith(b"\x89PNG")


@pytest.mark.parametrize("size", range(2, 9))
def test_races_of_any_size_fit(size):
    for me in (0, size - 1):
        _clear(draw_card(dataclasses.replace(BUSY, race=_race(size, me)), "race").svg())


@pytest.mark.parametrize("best", [1, 2, 3, 12])
def test_tied_months_fit(best):
    months = [28] * best + [9] * (12 - best)
    _clear(draw_card(dataclasses.replace(BUSY, months=months), "months").svg())


def test_every_transit_type_has_its_sign():
    assert set(recap_cards._signs()) == set(SIGNS)
    for sign in SIGNS:
        ET.fromstring(
            draw_card(dataclasses.replace(BUSY, kind=_type(sign)), "end").svg()
        )


def test_shared_images_keep_money_times_and_friends_out():
    for card in SHAREABLE:
        words = " ".join(
            t.text or "" for t in ET.fromstring(draw_card(BUSY, card).svg()).iter()
        )
        assert "$" not in words and "Maximiliana" not in words.title(), card
        assert " am" not in words and " pm" not in words, card


def test_drawings_dont_share_ids():
    # They're all in one page, where the first of two would win.
    seen: dict[str, str] = {}
    for card in CARDS:
        for found in set(re.findall(r'\bid="([^"]+)"', draw_card(BUSY, card).body)):
            assert seen.setdefault(found, card) == card, found


def test_every_line_name_stays_on_its_tile_and_clear_of_the_track():
    for line in read_lines():
        top = Top(line.operator, line.operator, line.code, line.name, 47)
        recap = dataclasses.replace(QUIET, top=top)
        svg = draw_card(recap, "line").svg()
        _clear(svg)
        words = [b for b in _boxes(svg) if not b[0].isdigit()]
        assert all(b[4] < 1040 for b in words if b[4] < 1700), line

        lines, size = recap_cards._tile_name(top, 260)
        assert len(lines) <= 2 and size >= 24, line
        assert all(text_width(w, "display", size) <= 260 for w in lines), line
        _clear(draw_card(recap, "end").svg())


def test_a_long_name_breaks_after_a_slash():
    lines, _size = recap_cards._two_lines("VAN NESS/MISSION", 44, 250)
    assert lines == ["VAN NESS/", "MISSION"]


@pytest.mark.parametrize("color", PICKED)
def test_every_friends_color_shows_on_the_race(color):
    assert contrast(recap_cards._lifted(color), recap_cards.TEAL) >= 3.6
