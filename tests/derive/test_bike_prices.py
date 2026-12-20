"""Tests for estimating Lyft Bike rides that have no receipt."""

from datetime import date, datetime

from clippertv.derive.bike_prices import (
    BikeRate,
    estimate,
    minutes_billed,
    published_rate,
)


def test_every_started_minute_is_billed():
    start = datetime(2026, 12, 16, 15, 14, 11)
    assert minutes_billed(start, datetime(2026, 12, 16, 15, 19, 12)) == 6
    assert minutes_billed(start, datetime(2026, 12, 16, 15, 19, 11)) == 5
    assert minutes_billed(start, None) == 0


def test_estimate_matches_a_real_receipt():
    # 6 min at $0.17 = $1.02 + $0.09 SF tax = $1.11, as the receipt says.
    start = datetime(2026, 12, 16, 15, 14, 11)
    end = datetime(2026, 12, 16, 15, 19, 12)
    assert estimate(start, end, BikeRate(0.17)) == 1.11


def test_unlock_fee_is_taxed_too():
    start, end = datetime(2021, 7, 3, 19, 1), datetime(2021, 7, 3, 19, 17)
    # $3.00 + 16 x $0.20 = $6.20, plus 8.625% = $6.73, as that receipt says.
    assert estimate(start, end, BikeRate(0.20, unlock=3.00)) == 6.73


def test_published_rate_by_date():
    assert published_rate(date(2019, 7, 1)).per_minute == 0.15  # before the table
    assert published_rate(date(2022, 6, 1)).per_minute == 0.20
    assert published_rate(date(2025, 8, 29)).per_minute == 0.15
    assert published_rate(date(2026, 12, 1)).per_minute == 0.17
