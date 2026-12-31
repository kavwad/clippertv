"""One-time pages for limits ClipperTV is close to outgrowing."""

import libsql
import pytest

from clippertv import paging
from clippertv.data.db import Database
from clippertv.data.migrate import migrate
from clippertv.scheduler.growth import check_growth


@pytest.fixture
def db():
    conn = libsql.connect(":memory:")
    migrate(conn)
    return Database(lambda: conn)


@pytest.fixture
def pages(monkeypatch):
    sent: list[dict] = []
    monkeypatch.setattr(paging, "page", lambda line, **_: sent.append(line))
    return sent


def _friends(db, n: int) -> None:
    for name in ["me", *(f"u{i}" for i in range(n))]:
        db.execute(
            "INSERT INTO users (id, email) VALUES (?, ?)", [name, f"{name}@example.com"]
        )
    for i in range(n):
        db.execute(
            "INSERT INTO comparison_shares"
            " (id, inviter_user_id, invitee_email, invitee_user_id, status)"
            " VALUES (?, ?, ?, ?, 'accepted')",
            # Half invited by this rider, half inviting them.
            [f"s{i}", *(("me", f"x{i}", f"u{i}") if i % 2 else (f"u{i}", "x", "me"))],
        )
    db.commit()


def _run(db, trigger: str, minutes: int) -> None:
    db.execute(
        "INSERT INTO ingest_runs (started_at, finished_at, trigger, status)"
        " VALUES ('2026-12-25 13:00:00', ?, ?, 'ok')",
        [f"2026-12-25 13:{minutes:02d}:00", trigger],
    )
    db.commit()


def test_nothing_pages_below_the_limits(db, pages):
    _friends(db, 24)
    _run(db, "daily", 4)
    assert check_growth(db) == []
    assert pages == []


def test_a_limit_pages_once_and_says_why(db, pages):
    _friends(db, 25)
    assert check_growth(db) == ["friends-25"]
    [page] = pages
    assert page["event"] == "growth.check"
    [limit] = page["limits"]
    assert limit["value"] == 25
    assert "Race tab" in limit["why"]
    assert check_growth(db) == []
    assert len(pages) == 1


def test_slow_imports_page(db, pages):
    _run(db, "weekly", 45)
    _run(db, "first import", 22)
    assert check_growth(db) == ["ingest-minutes-40", "first-import-minutes-20"]
    assert len(pages) == 1  # together


def test_the_first_import_warning_does_not_use_up_the_next(db, pages):
    db.execute(
        "INSERT INTO growth_pages (name, paged_at, value)"
        " VALUES ('ingest-minutes-30', '2026-12-30T13:30:39+00:00', 30.5)"
    )
    _run(db, "daily", 31)
    assert check_growth(db) == []
    _run(db, "daily", 41)
    assert check_growth(db) == ["ingest-minutes-40"]


def test_a_broken_check_pages_but_never_raises(db, pages):
    db.execute("DROP TABLE growth_pages")
    assert check_growth(db) == []
    assert pages[0]["outcome"] == "error"
