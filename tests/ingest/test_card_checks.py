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
TOMORROW = date(2026, 2, 2)


def test_days_never_asked_for_are_gaps():
    checks = add_answers([], [Answer(JAN_10, JAN_31, 5)], JAN_31, TODAY)
    assert checks == [Check(JAN_10, JAN_31)]
    assert gaps([checks], JAN_1, JAN_31, TODAY) == [(JAN_1, date(2026, 1, 9))]


def test_an_empty_answer_is_believed_the_second_day_it_comes():
    empty = Answer(JAN_1, JAN_31, 0)
    once = add_answers([], [empty], JAN_31, TODAY)
    # Asking again the same day proves nothing, and isn't due either.
    assert add_answers(once, [empty], JAN_31, TODAY) == once
    assert gaps([once], JAN_1, JAN_31, TODAY) == []
    assert gaps([once], JAN_1, JAN_31, TOMORROW) == [(JAN_1, JAN_31)]

    twice = add_answers(once, [empty], JAN_31, TOMORROW)
    assert gaps([twice], JAN_1, JAN_31, TOMORROW + timedelta(days=9)) == []


def test_rides_settle_a_day_for_good():
    empty, rides = Answer(JAN_1, JAN_31, 0), Answer(JAN_1, JAN_31, 3)
    checks = add_answers([], [empty, rides], JAN_31, TODAY)
    assert checks == [Check(JAN_1, JAN_31)]
    assert add_answers(checks, [empty], JAN_31, TOMORROW) == checks


def test_days_still_under_way_are_left_out():
    checks = add_answers([], [Answer(JAN_1, TODAY, 3)], JAN_31, TODAY)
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
    record_answers(db, ["1", "2"], [Answer(JAN_1, JAN_10, 4)], JAN_31, TODAY)
    record_answers(db, ["1"], [Answer(JAN_10, JAN_31, 1)], JAN_31, TODAY)
    assert load_checks(db, ["1", "2", "3"]) == {
        "1": [Check(JAN_1, JAN_31)],
        "2": [Check(JAN_1, JAN_10)],
        "3": [],
    }


def test_an_unchanged_answer_writes_nothing(db, monkeypatch):
    answers = [Answer(JAN_1, JAN_10, 0), Answer(date(2026, 1, 11), JAN_31, 2)]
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
