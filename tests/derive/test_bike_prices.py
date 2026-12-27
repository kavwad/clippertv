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
    assert published_rate(date(2026, 1, 19)).per_minute == 0.15
    assert published_rate(date(2026, 1, 20)).per_minute == 0.17
    assert published_rate(date(2027, 1, 21)).per_minute == 0.18


def test_non_members_pay_an_unlock_fee():
    assert published_rate(date(2024, 12, 1), member=False) == BikeRate(0.30, 3.99)
    assert published_rate(date(2026, 12, 1), member=False) == BikeRate(0.49, 1.00)


def test_only_full_minutes_of_a_reservation_are_billed():
    # 4 min held + 10 min ridden, at $0.17, plus tax.
    start, end = datetime(2026, 12, 1, 8, 0, 0), datetime(2026, 12, 1, 8, 10, 0)
    held = datetime(2026, 12, 1, 7, 55, 10)
    assert estimate(start, end, BikeRate(0.17), held) == 2.59
