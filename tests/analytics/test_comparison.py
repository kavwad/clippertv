"""Tests for cross-rider comparison alignment."""

from clippertv.analytics.comparison import align_riders, rider_span, viewer_window


def test_month_without_rides_is_zero_inside_a_riders_data():
    periods, series = align_riders(
        {"kaveh": [("2025-12", 5), ("2026-02", 3)], "bree": [("2026-01", 2)]}
    )
    assert periods == ["2025-12", "2026-01", "2026-02"]
    assert series == {"kaveh": [5, 0, 3], "bree": [None, 2, None]}


def test_fetched_months_after_the_last_ride_are_zero():
    periods, series = align_riders(
        {"kaveh": [("2026-01", 5)], "bree": [("2026-01", 2)]},
        through={"kaveh": "2026-03", "bree": "2026-02"},
    )
    assert periods == ["2026-01", "2026-02", "2026-03"]
    assert series == {"kaveh": [5, 0, 0], "bree": [2, 0, None]}


def test_window_cuts_both_ends_and_drops_riders_outside_it():
    periods, series = align_riders(
        {
            "kaveh": [("2026-02", 5), ("2026-03", 1)],
            "bree": [("2025-06", 9), ("2026-02", 2), ("2026-05", 7)],
            "sam": [("2025-01", 4)],
        },
        window=("2026-02", "2026-03"),
    )
    assert periods == ["2026-02", "2026-03"]
    assert series == {"kaveh": [5, 1], "bree": [2, 0]}


def test_riders_without_rides_have_no_line():
    counts = {"kaveh": [("2026-01", 5)], "bree": [], "sam": [("2026-01", 0)]}
    assert align_riders(counts) == (["2026-01"], {"kaveh": [5]})
    assert align_riders({"bree": []}) == ([], {})


def test_rider_span_ignores_a_fetch_older_than_the_last_ride():
    assert rider_span([("2026-01", 1), ("2026-04", 1)], "2026-02") == (
        "2026-01",
        "2026-04",
    )
    assert rider_span([], "2026-02") is None


def test_viewer_window_starts_with_the_race_and_ends_with_any_data():
    transit, bike = ("2023-01", "2026-12"), ("2025-03", "2026-08")
    assert viewer_window(bike, transit) == ("2025-03", "2026-12")
    assert viewer_window(None, transit) == transit
    assert viewer_window(None, None) is None
