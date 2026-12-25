"""The streak a rider is on now."""

from datetime import date, timedelta

import pytest

from clippertv.analytics.streaks import best_streak, current_streak, headline_streaks


def _run(last: date, count: int, step: int = 1) -> list[date]:
    return [last - timedelta(days=step * i) for i in range(count)]


@pytest.mark.parametrize("behind, going", [(0, True), (2, True), (3, False)])
def test_a_day_streak_outlasts_late_data_but_not_a_missed_day(behind, going):
    last = date(2026, 12, 20)
    run = current_streak(_run(last, 5), "days", last + timedelta(behind))
    assert (run is not None) is going
    if run:
        assert (run.length, run.first, run.last) == (5, date(2026, 12, 16), last)


def test_only_the_latest_run_counts():
    days = _run(date(2026, 12, 20), 4) + _run(date(2026, 10, 30), 30)
    run = current_streak(days, "days", date(2026, 12, 20))
    assert run is not None and run.length == 4


@pytest.mark.parametrize(
    "through, going",
    [
        (date(2026, 12, 19), True),  # the Saturday ending the next, unridden week
        (date(2026, 12, 20), True),  # its rides may still be on their way
        (date(2026, 12, 21), False),
    ],
)
def test_a_week_streak_ends_only_after_a_whole_week_without(through, going):
    # A Saturday, the Sunday after it, and the week after's Friday.
    days = [date(2026, 11, 28), date(2026, 11, 29), date(2026, 12, 11)]
    run = current_streak(days, "weeks", through)
    assert (run is not None) is going
    if run:
        assert (run.length, run.first) == (3, date(2026, 11, 28))


def test_short_runs_are_not_a_streak():
    days = _run(date(2026, 12, 20), 2)
    assert current_streak(days, "days", date(2026, 12, 20)) is None
    assert current_streak([], "weeks", date(2026, 12, 20)) is None


def test_the_best_is_the_longest_and_the_latest_of_equals():
    days = _run(date(2026, 3, 9), 5) + _run(date(2026, 6, 9), 5)
    best = best_streak(days + _run(date(2026, 12, 20), 4), "days")
    assert best is not None and (best.length, best.last) == (5, date(2026, 6, 9))
    assert best_streak(_run(date(2026, 3, 9), 2), "days") is None


def test_weeks_show_only_when_no_day_streak_is_going():
    last = date(2026, 12, 20)
    weekly = _run(last, 10, 7)

    def shown(days):
        return [run and (run.length, run.unit) for run in headline_streaks(days, last)]

    assert shown(_run(last, 4) + weekly) == [(4, "days"), (4, "days")]
    assert shown(weekly) == [(10, "weeks"), (10, "weeks")]
    assert shown(_run(date(2026, 10, 1), 6)) == [None, (6, "days")]
    assert shown([last]) == [None, None]
