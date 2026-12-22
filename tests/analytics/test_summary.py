"""Tests for summary stats computation."""

from datetime import date

from clippertv.analytics.summary import (
    compute_summary,
    covered_through,
    last_month_end,
    month_to_date,
)
from clippertv.data.domain import AggregateBucket, RiderSummary


def test_basic_summary():
    current = [
        AggregateBucket(period="2026-03", category="BART", count=10, total_fare=45.50),
        AggregateBucket(
            period="2026-03", category="Muni Bus", count=5, total_fare=12.50
        ),
    ]
    previous = [
        AggregateBucket(period="2026-02", category="BART", count=8, total_fare=36.40),
    ]
    result = compute_summary(current, previous, most_recent_date="2026-03-15")
    assert isinstance(result, RiderSummary)
    assert result.trips_this_month == 15
    assert result.cost_this_month == 58.0
    assert result.most_used_mode == "BART"


def test_diff_text_fewer():
    current = [
        AggregateBucket(period="2026-03", category="BART", count=5, total_fare=20.0)
    ]
    previous = [
        AggregateBucket(period="2026-02", category="BART", count=10, total_fare=40.0)
    ]
    result = compute_summary(current, previous, most_recent_date="2026-03-15")
    assert result.trip_diff == 5
    assert result.trip_diff_text == "fewer"
    assert result.cost_diff_text == "less"


def test_diff_text_more():
    current = [
        AggregateBucket(period="2026-03", category="BART", count=10, total_fare=40.0)
    ]
    previous = [
        AggregateBucket(period="2026-02", category="BART", count=5, total_fare=20.0)
    ]
    result = compute_summary(current, previous, most_recent_date="2026-03-15")
    assert result.trip_diff_text == "more"
    assert result.cost_diff_text == "more"


def test_no_previous_month():
    current = [
        AggregateBucket(period="2026-03", category="BART", count=10, total_fare=40.0)
    ]
    result = compute_summary(current, [], most_recent_date="2026-03-15")
    # No previous month: trips_prev=0, trips_now=10 → diff=10, "more"
    assert result.trip_diff == 10
    assert result.trip_diff_text == "more"


def test_month_to_date_compares_same_days_last_month():
    mtd = month_to_date("2026-12", date(2026, 12, 10), date(2026, 12, 10))
    assert mtd is not None
    assert (mtd.start, mtd.end) == (date(2026, 12, 1), date(2026, 12, 11))
    assert (mtd.prev_start, mtd.prev_end) == (date(2026, 11, 1), date(2026, 11, 11))
    assert mtd.through == date(2026, 12, 10)


def test_month_to_date_stops_at_end_of_a_shorter_month():
    mtd = month_to_date("2026-03", date(2026, 3, 30), date(2026, 3, 30))
    assert mtd is not None
    assert (mtd.prev_start, mtd.prev_end) == (date(2026, 2, 1), date(2026, 3, 1))


def test_month_to_date_spans_new_year():
    mtd = month_to_date("2027-01", date(2027, 1, 5), date(2027, 1, 5))
    assert mtd is not None
    assert mtd.prev_start == date(2026, 12, 1)


def test_a_month_the_data_has_passed_is_complete():
    assert month_to_date("2026-11", date(2026, 12, 1), date(2026, 12, 1)) is None


def test_covered_through_is_the_day_before_the_fetch():
    assert covered_through(date(2026, 12, 21), date(2026, 12, 18)) == date(2026, 12, 20)
    assert covered_through(date(2026, 12, 21), None) == date(2026, 12, 20)


def test_covered_through_includes_rides_from_the_fetch_day():
    assert covered_through(date(2026, 12, 21), date(2026, 12, 21)) == date(2026, 12, 21)


def test_month_to_date_cuts_last_month_where_the_rides_stop():
    mtd = month_to_date("2026-12", date(2026, 12, 21), date(2026, 12, 20))
    assert mtd is not None
    assert mtd.through == date(2026, 12, 20)
    assert mtd.prev_end == date(2026, 11, 21)


def test_last_month_end_follows_what_a_source_covers():
    dec, nov, feb = date(2026, 12, 1), date(2026, 11, 1), date(2026, 2, 1)
    assert last_month_end(dec, nov, date(2026, 12, 19)) == date(2026, 11, 20)
    # Stops before December: none of November counts.
    assert last_month_end(dec, nov, date(2026, 11, 24)) == nov
    # Covers December whole, or a longer month than the last.
    assert last_month_end(dec, nov, date(2027, 1, 2)) == dec
    assert last_month_end(date(2026, 3, 1), feb, date(2026, 3, 30)) == date(2026, 3, 1)
    # All of February covered: all of January counts, the 29th to 31st too.
    assert last_month_end(feb, date(2026, 1, 1), date(2026, 2, 28)) == feb
