"""Tests for which months charts cover, and lining riders up on them."""

from datetime import date

from clippertv.analytics.comparison import align_riders, full_months, viewer_window

CHRISTMAS = date(2026, 12, 25)


def test_the_current_month_is_left_out():
    months = ["2026-10", "2026-12"]
    assert full_months(months, CHRISTMAS, CHRISTMAS) == ("2026-10", "2026-11")
    assert full_months(["2026-12"], CHRISTMAS, CHRISTMAS) is None
    assert full_months([], CHRISTMAS, CHRISTMAS) is None


def test_months_run_to_the_last_fetch_even_without_rides():
    assert full_months(["2026-02"], CHRISTMAS, CHRISTMAS) == ("2026-02", "2026-11")
    # Without a fetch, all we know is the last ride.
    assert full_months(["2026-02"], None, CHRISTMAS) == ("2026-02", "2026-02")


def test_a_month_the_last_fetch_cut_short_is_left_out():
    months = ["2026-06", "2026-08"]
    assert full_months(months, date(2026, 8, 20), CHRISTMAS) == ("2026-06", "2026-07")
    # A fetch on the 1st completes the month before.
    assert full_months(months, date(2026, 9, 1), CHRISTMAS) == ("2026-06", "2026-08")
    # Rides from another source after it show the data goes on.
    months.append("2026-10")
    assert full_months(months, date(2026, 8, 20), CHRISTMAS) == ("2026-06", "2026-10")


def test_january_follows_december():
    assert full_months(["2025-12"], date(2026, 1, 9), date(2026, 1, 9)) == (
        "2025-12",
        "2025-12",
    )


def test_align_is_zero_inside_a_riders_months_and_none_outside():
    periods, series = align_riders(
        {"kaveh": [("2025-12", 5), ("2026-02", 3)], "bree": [("2026-01", 2)]},
        {"kaveh": ("2025-12", "2026-03"), "bree": ("2026-01", "2026-02")},
    )
    assert periods == ["2025-12", "2026-01", "2026-02", "2026-03"]
    assert series == {"kaveh": [5, 0, 3, 0], "bree": [None, 2, 0, None]}


def test_window_cuts_both_ends_and_drops_riders_outside_it():
    counts = {
        "kaveh": [("2026-02", 5), ("2026-03", 1)],
        "bree": [("2025-06", 9), ("2026-02", 2), ("2026-05", 7)],
        "sam": [("2025-01", 4)],
        "new": [],
    }
    spans = {
        "kaveh": ("2026-02", "2026-03"),
        "bree": ("2025-06", "2026-05"),
        "sam": ("2025-01", "2025-01"),
    }
    periods, series = align_riders(counts, spans, ("2026-02", "2026-03"))
    assert periods == ["2026-02", "2026-03"]
    assert series == {"kaveh": [5, 1], "bree": [2, 0]}
    assert align_riders({"new": []}, {}) == ([], {})


def test_viewer_window_starts_with_the_race_and_ends_with_any_data():
    transit, bike = ("2023-01", "2026-12"), ("2025-03", "2026-08")
    assert viewer_window(bike, transit) == ("2025-03", "2026-12")
    assert viewer_window(None, transit) == transit
    assert viewer_window(None, None) is None
