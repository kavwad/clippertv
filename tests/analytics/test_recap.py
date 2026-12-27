"""A year's recap: which numbers it uses, and what it leaves out."""

from collections import Counter
from datetime import date, datetime, timedelta

import pytest

from clippertv.analytics.recap import (
    MIN_RIDES,
    SIGNS,
    as_far_as,
    build_recap,
    finished_years,
    recap_years,
)
from clippertv.analytics.transfers import TransferSavings
from clippertv.data.domain import Ride

MONDAY = date(2026, 3, 2)


def _ride(
    when: datetime, op="Muni", route: str | None = "7", transfer=False, source="csv"
):
    return Ride(
        id=0,
        account_number="900",
        ts=when,
        operator=op,
        mode=op,
        location=None,
        end_location=None,
        route=route,
        fare=2.5,
        source=source,
        journey=0,
        transfer=transfer,
    )


def _recap(rides, year=2026, through=date(2026, 12, 31), ends=None):
    """A recap from rides alone, counted up the way the database does."""
    ends = ends or {}
    groups: dict[tuple, list[str]] = {}
    for r in rides:
        start, end = ends.get(r.operator, (None, None))
        key = (r.operator, r.mode, r.route, start, end, f"{r.ts:%Y-%m}")
        groups.setdefault(key, []).append(r.ts.isoformat())
    return build_recap(
        year,
        name="Sam",
        through=through,
        rows=[(*key, len(ts), min(ts)) for key, ts in groups.items()],
        days=sorted(Counter(r.ts.date() for r in rides).items()),
        rides=rides,
        buckets=[],
        purchases=[],
        savings=TransferSavings(0, 0, 0.0),
    )


def _daily(count, hour=12, first=MONDAY, step=1, **kwargs):
    start = datetime(first.year, first.month, first.day, hour)
    return [_ride(start + timedelta(days=i * step), **kwargs) for i in range(count)]


def test_a_year_needs_enough_rides():
    assert _recap(_daily(MIN_RIDES - 1)) is None
    few = _recap(_daily(MIN_RIDES))
    assert few and few.rides == MIN_RIDES
    # Two weeks in one month: no months, miles, bill or race to speak of.
    assert few.cards() == ["open", "rides", "days", "line", "systems", "type", "end"]


def test_lyft_bike_counts_only_for_someone_with_nothing_else():
    bikes = _daily(20, op="Lyft Bike", route=None)
    both = _recap([*_daily(12), *bikes])
    assert both and (both.rides, both.bikes) == (12, 20)
    assert "Lyft Bike" not in both.by_system
    alone = _recap(bikes)
    assert alone and (alone.rides, alone.bikes) == (20, 0)
    assert alone.top.system == "Lyft Bike" and "systems" not in alone.cards()
    assert alone.kind.sign != "LOCAL"  # every ride is on the only thing they ride


def test_most_ridden_is_a_line_or_a_system_without_them():
    lines = [*_daily(12, route="7"), *_daily(11, route="38")]
    bart = _daily(20, op="BART", route=None)
    # Muni has more rides than BART, so its line is named, though BART as a
    # whole has more than any one line.
    muni = _recap([*lines, *bart])
    assert muni and (muni.top.system, muni.top.code, muni.top.rides) == (
        "Muni",
        "7",
        12,
    )
    rail = _recap([*lines, *_daily(30, op="BART", route=None)])
    assert rail and (rail.top.system, rail.top.code, rail.top.rides) == (
        "BART",
        None,
        30,
    )


@pytest.mark.parametrize(
    ("sign", "rides"),
    [
        ("OWL", _daily(20, hour=23, route=None)),
        ("EARLY BIRD", _daily(20, hour=5, route=None)),
        ("COMMUTER", _daily(5, hour=8, route="7") + _daily(5, hour=17, route="38")),
        ("WEEKENDER", _daily(20, first=date(2026, 3, 7), step=7, route=None)),
        ("SEA LEGS", _daily(20, op="SF Bay Ferry", route=None)),
        ("CONNECTOR", _daily(20, route=None, transfer=True)),
        ("LOCAL", _daily(20, route="7") + _daily(10, op="BART", route=None)),
        (
            "EXPLORER",
            [
                r
                for op in ("Muni", "BART", "Caltrain", "VTA", "SamTrans", "SMART")
                for r in _daily(5, op=op, route=None)
            ]
            + _daily(5, op="AC Transit", route="51B"),
        ),
        (
            "REGULAR",
            [r for n in range(6) for r in _daily(5, route=str(n + 1), step=2)],
        ),
        (
            "ON RAILS",
            _daily(10, op="BART", route=None) + _daily(10, op="Caltrain", route=None),
        ),
    ],
)
def test_transit_types(sign, rides):
    recap = _recap(rides)
    assert recap and recap.kind.sign == sign
    assert sign in SIGNS


def test_hand_entered_rides_have_no_time_of_day():
    typed = _daily(30, hour=0, route=None, source="manual")
    recap = _recap([*typed, *_daily(12, hour=12, route=None)])
    assert recap and recap.kind.sign != "OWL" and recap.rides == 42


def test_miles_need_both_ends():
    ends = {"BART": ("bart:16TH", "bart:MLBR")}
    known = _recap(_daily(20, op="BART", route=None), ends=ends)
    back = _recap(_daily(20, op="BART", route=None), ends={"BART": ends["BART"][::-1]})
    assert known and back
    assert known.total_miles == back.total_miles > 100
    unknown = _recap(_daily(20, op="BART", route=None))
    assert unknown and unknown.total_miles == 0 and "miles" not in unknown.cards()


def test_as_far_as_never_overstates():
    assert as_far_as(50)[1] == "San Francisco to San Jose."
    assert as_far_as(504)[1] == "San Francisco to Los Angeles."
    assert as_far_as(20_000)[1] == "and all the way back."


def test_recaps_open_on_january_1():
    rows = [
        ("Muni", "Muni", "7", None, None, f"{y}-05", n, f"{y}-05-01T08:00:00")
        for y, n in ((2023, 40), (2024, 3), (2025, 40), (2026, 40))
    ]
    assert list(recap_years(rows)) == [2023, 2025, 2026]
    assert finished_years(rows, date(2026, 12, 31), early=False) == [2025, 2023]
    assert finished_years(rows, date(2026, 11, 30), early=True) == [2025, 2023]
    assert finished_years(rows, date(2026, 12, 1), early=True) == [2026, 2025, 2023]
    assert finished_years(rows, date(2027, 1, 1), early=False) == [2026, 2025, 2023]
