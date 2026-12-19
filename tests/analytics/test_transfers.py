"""Transfer savings, priced from the rider's own fares."""

from datetime import date, datetime

import pytest

from clippertv.analytics.transfers import transfer_savings
from clippertv.data.domain import Ride

_ids = iter(range(1, 10_000))


def ride(ts, operator, fare, *, transfer=False, start=None, end=None, src="csv"):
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
