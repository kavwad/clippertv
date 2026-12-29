"""Which days Clipper has answered for, and which to ask for again."""

from datetime import date, timedelta

import libsql
import pytest

from clippertv.data.db import Database
from clippertv.data.migrate import migrate
from clippertv.ingest.card_checks import (
    Answer,
    Check,
    add_answers,
    gaps,
    load_checks,
    record_answers,
    windows,
)

JAN_1, JAN_10, JAN_31 = date(2026, 1, 1), date(2026, 1, 10), date(2026, 1, 31)
TODAY = date(2026, 2, 1)


def rides(start: date, end: date, *cards: str) -> Answer:
    """What Clipper sent for some days: rides on these cards, or none at all."""
    return Answer(start, end, frozenset(cards))


def after(days: int) -> date:
    return TODAY + timedelta(days=days)


def test_days_never_asked_for_are_gaps():
    checks = add_answers([], [rides(JAN_10, JAN_31, "1")], "1", JAN_31, TODAY)
    assert checks == [Check(JAN_10, JAN_31)]
    assert gaps([checks], JAN_1, JAN_31, TODAY) == [(JAN_1, date(2026, 1, 9))]


def test_an_empty_answer_is_asked_for_again_over_a_month():
    empty = rides(JAN_1, JAN_31)
    checks: list[Check] = []
    asked = []
    for day in range(100):
        if gaps([checks], JAN_1, JAN_31, after(day)):
            checks = add_answers(checks, [empty], "1", JAN_31, after(day))
            asked.append(day)
    assert asked == [0, 1, 15, 29]


def test_asking_again_too_soon_does_not_count():
    empty = rides(JAN_1, JAN_31)
    once = add_answers([], [empty], "1", JAN_31, TODAY)
    assert add_answers(once, [empty], "1", JAN_31, TODAY) == once
    twice = add_answers(once, [empty], "1", JAN_31, after(1))
    assert twice != once
    assert add_answers(twice, [empty], "1", JAN_31, after(2)) == twice


def test_the_usual_runs_settle_days_without_rides():
    """Someone who rarely rides costs no more requests than anyone else."""
    checks = [Check(date(2023, 1, 1), after(-30))]
    for n in range(-20, 100):
        today = after(n)
        back = 65 if today.weekday() == 0 else 7
        window = rides(today - timedelta(days=back), today)
        yesterday = today - timedelta(days=1)
        checks = add_answers(checks, [window], "1", yesterday, today)
        first = date(2023, 1, 1) if n > -10 else yesterday
        if n > 60:
            assert gaps([checks], first, yesterday, today) == []


def test_rides_settle_a_day_for_good():
    empty, some = rides(JAN_1, JAN_31), rides(JAN_1, JAN_31, "1")
    checks = add_answers([], [empty, some], "1", JAN_31, TODAY)
    assert checks == [Check(JAN_1, JAN_31)]
    assert add_answers(checks, [empty], "1", JAN_31, after(1)) == checks


def test_a_cards_first_rides_undo_its_empty_answers():
    """Clipper has loaded its history now; it hadn't when it sent nothing."""
    checks: list[Check] = []
    for day in (0, 1, 15, 29):
        checks = add_answers(checks, [rides(JAN_1, JAN_31)], "1", JAN_31, after(day))
    assert gaps([checks], JAN_1, JAN_31, after(99)) == []
    week = date(2026, 1, 25)
    checks = add_answers(checks, [rides(week, JAN_31, "1")], "1", JAN_31, after(30))
    assert checks == [Check(week, JAN_31)]
    assert gaps([checks], JAN_1, JAN_31, after(30)) == [(JAN_1, date(2026, 1, 24))]


def test_another_cards_rides_settle_nothing():
    answer = rides(JAN_1, JAN_31, "1")
    checks = add_answers([], [answer], "2", JAN_31, TODAY)
    assert gaps([checks], JAN_1, JAN_31, after(1)) == [(JAN_1, JAN_31)]


def test_days_still_under_way_are_left_out():
    checks = add_answers([], [rides(JAN_1, TODAY, "1")], "1", JAN_31, TODAY)
    assert checks == [Check(JAN_1, JAN_31)]


def test_one_cards_gap_is_enough_to_ask():
    asked = [Check(JAN_1, JAN_31)]
    assert gaps([asked, []], JAN_1, JAN_31, TODAY) == [(JAN_1, JAN_31)]


def test_windows_go_newest_first_up_to_the_limit():
    runs = [(date(2023, 1, 1), date(2025, 12, 31)), (JAN_10, JAN_10)]
    asking = windows(runs, days=92, limit=3)
    assert asking[0] == (JAN_10, JAN_10)
    assert asking[1] == (date(2025, 10, 1), date(2025, 12, 31))
    assert asking[2] == (date(2025, 7, 1), date(2025, 9, 30))
    # With no limit, every day is in exactly one window.
    every = windows(runs, days=92, limit=99)
    total = sum((end - start).days + 1 for start, end in every)
    assert total == (date(2025, 12, 31) - date(2023, 1, 1)).days + 2


@pytest.fixture
def db():
    db = Database(lambda: libsql.connect(":memory:"))
    migrate(db.conn)
    return db


def test_answers_are_kept_for_every_card_and_join_up(db):
    record_answers(db, ["1", "2"], [rides(JAN_1, JAN_10, "1", "2")], JAN_31, TODAY)
    record_answers(db, ["1"], [rides(JAN_10, JAN_31, "1")], JAN_31, TODAY)
    assert load_checks(db, ["1", "2", "3"]) == {
        "1": [Check(JAN_1, JAN_31)],
        "2": [Check(JAN_1, JAN_10)],
        "3": [],
    }


def test_an_unchanged_answer_writes_nothing(db, monkeypatch):
    answers = [rides(JAN_1, JAN_10), rides(date(2026, 1, 11), JAN_31, "1")]
    record_answers(db, ["1"], answers, JAN_31, TODAY)
    before = load_checks(db, ["1"])
    written = []
    monkeypatch.setattr(
        "clippertv.ingest.card_checks.insert_rows",
        lambda _db, _table, _cols, rows: written.extend(rows),
    )
    record_answers(db, ["1"], answers, JAN_31, TODAY)
    assert written == []
    assert load_checks(db, ["1"]) == before
