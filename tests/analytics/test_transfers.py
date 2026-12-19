"""Transfer savings, priced from the rider's own fares."""

from datetime import date, datetime

import pytest

from clippertv.analytics.transfers import discounted_transfer, transfer_savings
from clippertv.data.domain import Ride

_ids = iter(range(1, 10_000))


def ride(
    ts, operator, fare, *, transfer=False, start=None, end=None, src="csv", seen=False
):
    return Ride(
        id=next(_ids),
        account_number="A",
        ts=datetime.fromisoformat(ts),
        operator=operator,
        mode=operator,
        location=start,
        end_location=end,
        route=None,
        fare=fare,
        source=src,
        journey=0,
        transfer=transfer,
        operator_seen=seen,
    )


DEC = (date(2026, 12, 1), date(2027, 1, 1))


def test_free_muni_transfer_saves_the_muni_fare():
    rides = [
        ride("2026-11-20T09:00", "Muni", 2.85),
        ride("2026-12-02T08:00", "BART", 4.4, start="A", end="B"),
        ride("2026-12-02T08:30", "Muni", 0.0, transfer=True),
    ]
    got = transfer_savings(rides, *DEC)
    assert (got.free, got.reduced) == (1, 0)
    assert got.saved == pytest.approx(2.85)


def test_reduced_bart_fare_compares_the_same_stops():
    rides = [
        ride("2026-12-01T08:00", "BART", 4.4, start="A", end="B"),
        ride("2026-12-01T09:00", "BART", 9.0, start="A", end="C"),
        ride("2026-12-03T08:00", "Muni", 2.85),
        ride("2026-12-03T08:20", "BART", 1.55, transfer=True, start="A", end="B"),
    ]
    got = transfer_savings(rides, *DEC)
    assert (got.free, got.reduced) == (0, 1)
    assert got.saved == pytest.approx(2.85)


def test_uses_the_fare_in_force_at_the_time():
    rides = [
        ride("2026-01-05T09:00", "Muni", 2.5),
        ride("2026-12-01T09:00", "Muni", 3.0),
        ride("2026-12-01T09:30", "Muni", 0.0, transfer=True),
    ]
    assert transfer_savings(rides, *DEC).saved == pytest.approx(3.0)


def test_no_fare_to_compare_or_a_pass_month_saves_nothing():
    no_history = [ride("2026-12-01T09:30", "Muni", 0.0, transfer=True)]
    assert transfer_savings(no_history, *DEC).count == 0
    pass_month = [
        ride("2026-11-01T09:00", "Muni", 2.85),
        ride("2026-12-01T09:00", "Muni", 0.0),
        ride("2026-12-01T09:30", "Muni", 0.0, transfer=True),
    ]
    assert transfer_savings(pass_month, *DEC).count == 0


def test_only_counts_transfers_in_the_span():
    rides = [
        ride("2026-11-01T09:00", "Muni", 2.85),
        ride("2026-11-01T09:30", "Muni", 0.0, transfer=True),
    ]
    assert transfer_savings(rides, *DEC).count == 0


YEAR_2021 = (date(2021, 1, 1), date(2022, 1, 1))


def test_cross_operator_transfers_before_regional_discounts_save_nothing():
    # A BART fare after Muni was a full fare before 2025-12-10, even if an
    # older, cheaper fare sits in the history to compare against.
    rides = [
        ride("2021-03-01T08:00", "BART", 4.0, start="A", end="B"),
        ride("2021-06-01T08:00", "Muni", 2.5),
        ride("2021-06-01T08:20", "BART", 3.7, transfer=True, start="A", end="B"),
    ]
    assert transfer_savings(rides, *YEAR_2021).count == 0
    assert not discounted_transfer(rides[2])


def test_same_operator_transfers_count_in_any_year():
    rides = [
        ride("2021-05-01T09:00", "Muni", 2.5),
        ride("2021-06-01T09:00", "Muni", 2.5),
        ride("2021-06-01T09:30", "Muni", 0.0, transfer=True, seen=True),
    ]
    got = transfer_savings(rides, *YEAR_2021)
    assert (got.free, got.saved) == (1, pytest.approx(2.5))


def test_regional_transfers_count_from_launch_day():
    before = ride("2025-12-09T08:20", "BART", 1.55, transfer=True)
    after = ride("2025-12-10T08:20", "BART", 1.55, transfer=True)
    assert not discounted_transfer(before)
    assert discounted_transfer(after)


def test_same_operator_transfer_survives_a_different_operator_between():
    # Muni, BART, Muni in one journey before 2025-12-10: the second Muni ride
    # still rides on the first one's transfer, and isn't read as a pass month.
    rides = [
        ride("2021-06-01T08:00", "Muni", 2.5),
        ride("2021-06-01T08:20", "BART", 3.7, transfer=True, start="A", end="B"),
        ride("2021-06-01T09:30", "Muni", 0.0, transfer=True, seen=True),
        ride("2021-06-03T08:00", "Muni", 2.5),
        ride("2021-06-03T08:30", "Muni", 0.0, transfer=True, seen=True),
    ]
    got = transfer_savings(rides, *YEAR_2021)
    assert (got.free, got.saved) == (2, pytest.approx(5.0))
