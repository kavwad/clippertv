"""Runs go back for days of history a card has no sure answer for."""

import json
import logging
from datetime import UTC, date, datetime, timedelta

import libsql
import pytest

from clippertv.auth.crypto import CredentialEncryption
from clippertv.data.db import Database
from clippertv.data.migrate import migrate
from clippertv.data.user_store import UserStore
from clippertv.ingest import clipper
from clippertv.ingest.card_checks import gaps, load_checks
from clippertv.ingest.clipper import AccountCard, ClipperUnavailable
from clippertv.scheduler.service import GAP_WINDOWS, HISTORY_START, run_ingestion
from tests.scheduler.import_simulation import simulate

SERVICE = "clippertv.scheduler.service"
HEADER = (
    "ACCOUNT NUMBER,START DATE/TIME,END DATE/TIME,START LOCATION,"
    "END LOCATION,FARE,OPERATOR,PASS,TRIP ID"
)
OLD, NEW = "100000000002", "100000000003"


class FakeClipper:
    """An account's cards and rides, and a day it fails on."""

    def __init__(self) -> None:
        self.cards = [OLD]
        self.rides: list[tuple[str, date]] = []
        self.broken: date | None = None
        self.fare = "$2.85"
        self.asked: list[tuple[date, date]] = []

    def login(self, session, _email, _password) -> None:
        session.csrf_token = "t"
        session.cards = [AccountCard(card) for card in self.cards]

    def download(self, _session, start: str, end: str, **_) -> str:
        first, last = date.fromisoformat(start), date.fromisoformat(end)
        self.asked.append((first, last))
        if self.broken and first <= self.broken <= last:
            raise ClipperUnavailable("CSV download failed: 500")
        rows = [
            f"{card},{day:%m/%d/%Y} 08:00:00,N/A,Judah,N/A,{self.fare},"
            f"Muni,Cash,{card}{day}"
            for card, day in self.rides
            if card in self.cards and first <= day <= last
        ]
        return "\n".join([HEADER, *rows]) if rows else ""


@pytest.fixture
def env(monkeypatch):
    db = Database(lambda: libsql.connect(":memory:"))
    migrate(db.conn)
    store = UserStore(
        client=db, crypto=CredentialEncryption(CredentialEncryption.generate_key())
    )
    user = store.create_user("a@example.com")
    store.set_clipper_credentials(user.id, "c@example.com", "pw")
    fake = FakeClipper()
    today = datetime.now(UTC).date()
    history = (today - HISTORY_START).days
    fake.rides = [(OLD, today - timedelta(days=n)) for n in range(3, history, 20)]

    monkeypatch.setattr(f"{SERVICE}.login", fake.login)
    monkeypatch.setattr(clipper, "download_csv", fake.download)
    monkeypatch.setattr(f"{SERVICE}._build_user_store", lambda: store)
    monkeypatch.setattr(f"{SERVICE}.time.sleep", lambda _s: None)
    monkeypatch.setattr(clipper.time, "sleep", lambda _s: None)
    monkeypatch.setattr(f"{SERVICE}.fetch_card_type", lambda *_: "Adult")
    monkeypatch.setattr(f"{SERVICE}.iter_orders", lambda *_a, **_k: [])
    monkeypatch.setattr("clippertv.data.db.get_database", lambda: db)
    return db, store, fake


def stored(db: Database, account: str) -> int:
    return db.execute(
        "SELECT COUNT(*) FROM raw_csv WHERE account_number = ?", [account]
    ).fetchone()[0]


def missing(db: Database, *accounts: str) -> list[tuple[date, date]]:
    """Gaps left up to a few days ago, as of a later day."""
    today = datetime.now(UTC).date()
    checks = load_checks(db, accounts).values()
    return gaps(
        checks, HISTORY_START, today - timedelta(days=3), today + timedelta(days=1)
    )


def run_until_caught_up(fake: FakeClipper) -> None:
    """Daily runs until one asks for the last week only."""
    for _ in range(20):
        fake.asked.clear()
        run_ingestion(days=7)
        if len(fake.asked) == 1:
            return
    raise AssertionError("still asking for history after 20 runs")


def test_a_first_import_leaves_no_gap_to_ask_for(env):
    db, _, fake = env
    run_ingestion(days=7)
    assert stored(db, OLD) == len(fake.rides)
    asked = len(fake.asked)
    run_ingestion(days=7)
    assert len(fake.asked) == asked + 1  # the last week, and nothing else


def test_a_card_added_later_gets_its_whole_history(env):
    db, _, fake = env
    run_ingestion(days=7)
    fake.cards.append(NEW)
    fake.rides += [(NEW, day) for _, day in list(fake.rides)]
    run_ingestion(days=7)
    assert stored(db, NEW) == stored(db, OLD)
    run_until_caught_up(fake)
    assert missing(db, OLD, NEW) == []


@pytest.mark.parametrize("wait", [1, 3, 10])
def test_a_new_card_clipper_loads_late_is_complete_the_next_morning(
    env, monkeypatch, wait
):
    db, _, fake = env
    run_ingestion(days=7)
    fake.cards.append(NEW)
    late = [(NEW, day) for _, day in fake.rides if day < date.today()]
    # Not ridden this week, so only a look further back can find it.
    late = [(card, day) for card, day in late if (date.today() - day).days > 9]
    start = date.today()

    for n in range(wait + 1):

        class Later(date):
            @classmethod
            def today(cls, _n=n) -> date:
                return start + timedelta(days=_n)

        monkeypatch.setattr(f"{SERVICE}.date", Later)
        if n == wait:
            fake.rides += late
        run_ingestion(days=7)
        assert stored(db, NEW) == (len(late) if n == wait else 0)


def test_an_old_cards_gap_is_filled_a_few_windows_a_run(env):
    db, _, fake = env
    run_ingestion(days=7)
    db.execute("DELETE FROM card_checks")
    db.execute("UPDATE clipper_cards SET created_at = '2026-01-01T00:00:00'")
    db.commit()
    fake.asked.clear()
    run_ingestion(days=7)
    assert len(fake.asked) == 1 + GAP_WINDOWS


def test_a_wrongly_empty_answer_is_asked_for_again(env):
    db, _, fake = env
    # The first import gets the last month; everything before it comes back empty.
    rides, fake.rides = fake.rides, fake.rides[:2]
    run_ingestion(days=7)
    fake.rides = rides
    run_ingestion(days=7)
    assert stored(db, OLD) == 2  # the same day: not asked again yet

    db.execute(
        "UPDATE card_checks SET last_blank = '2026-01-01' WHERE last_blank IS NOT NULL"
    )
    db.commit()
    run_until_caught_up(fake)
    assert stored(db, OLD) == len(rides)
    assert missing(db, OLD) == []


def test_a_window_clipper_cannot_serve_does_not_block_the_rest(env):
    db, _, fake = env
    run_ingestion(days=7)
    fake.cards.append(NEW)
    fake.rides += [(NEW, day) for _, day in list(fake.rides)]
    fake.broken = datetime.now(UTC).date() - timedelta(days=30)
    for _ in range(8):
        [result] = run_ingestion(days=7)
        assert result.error is None
    [(start, end)] = missing(db, OLD, NEW)
    assert start <= fake.broken <= end
    assert (end - start).days < 100


def test_deleting_an_account_deletes_its_checks(env):
    db, store, _ = env
    run_ingestion(days=7)
    [user] = store.get_all_users_with_credentials()
    assert db.execute("SELECT COUNT(*) FROM card_checks").fetchone()[0]
    store.delete_user(user)
    assert db.execute("SELECT COUNT(*) FROM card_checks").fetchone()[0] == 0


@pytest.mark.parametrize("runs_before", [0, 1])
def test_deleting_an_account_mid_download_leaves_nothing(env, monkeypatch, runs_before):
    """Blank answers too: during a first import, and while filling gaps."""
    db, store, fake = env
    fake.rides = []
    # A ride keeps the second run from being a first import all over again.
    if runs_before:
        fake.rides = [(OLD, datetime.now(UTC).date() - timedelta(days=3))]
        run_ingestion(days=7)
        fake.cards.append(NEW)
        fake.rides = []
        fake.asked.clear()
    [user] = store.get_all_users_with_credentials()

    def download(*args, **kwargs):
        text = fake.download(*args, **kwargs)
        if len(fake.asked) == 1 + runs_before:
            store.delete_user(user)
        return text

    monkeypatch.setattr(clipper, "download_csv", download)
    run_ingestion(days=7)
    assert db.execute("SELECT COUNT(*) FROM card_checks").fetchone()[0] == 0
    if runs_before:
        assert len(fake.asked) == 2  # no more windows after that


def test_one_bad_stretch_does_not_stop_a_first_import(env):
    db, store, fake = env
    fake.broken = datetime.now(UTC).date() - timedelta(days=400)
    [result] = run_ingestion(days=7)
    assert result.error is None
    assert store.has_clipper_rides(result.user_id)
    [(start, end)] = missing(db, OLD)
    assert start <= fake.broken <= end

    fake.broken = None
    run_until_caught_up(fake)
    assert stored(db, OLD) == len(fake.rides)


def test_a_first_import_fails_if_the_newest_month_does(env):
    _, _, fake = env
    fake.broken = datetime.now(UTC).date() - timedelta(days=2)
    [result] = run_ingestion(days=7, retry_after=-1)
    assert result.error and "500" in result.error


def test_a_slow_clipper_does_not_use_up_the_run(env, monkeypatch):
    _, _, fake = env
    run_ingestion(days=7)
    fake.cards.append(NEW)
    fake.asked.clear()
    monkeypatch.setattr(f"{SERVICE}.GAP_SECONDS", 0)
    run_ingestion(days=7)
    assert len(fake.asked) == 1  # the last week still came


def test_a_stretch_that_keeps_failing_is_reported_weekly(env, monkeypatch):
    db, _, fake = env
    run_ingestion(days=7)
    errors = []
    monkeypatch.setattr(
        f"{SERVICE}.logs.error", lambda name, *_a, **_k: errors.append(name)
    )
    fake.cards.append(NEW)
    fake.broken = datetime.now(UTC).date() - timedelta(days=200)
    run_ingestion(days=65)
    assert errors == []  # a rider who just joined: not yet
    db.execute("UPDATE users SET news_from = '2026-01-01 00:00:00'")
    db.commit()
    run_ingestion(days=7)
    assert errors == []
    run_ingestion(days=65)
    assert errors == ["ingest.gaps_unfilled"]


def test_a_failed_fetch_logs_whose_it_was_but_nothing_of_theirs(env, caplog):
    caplog.set_level(logging.INFO, logger="clippertv")
    _, store, fake = env
    fake.fare = "Maria Lopez 4111111111111111"  # a cell that isn't a fare
    [result] = run_ingestion(days=7, retry_after=-1)
    lines = [r.fields for r in caplog.records if hasattr(r, "fields")]
    [fetch] = [line for line in lines if line["event"] == "ingest.user"]
    [user] = store.get_all_users_with_credentials()
    assert (fetch["outcome"], fetch["user_id"]) == ("error", user.id)
    assert fetch["error"]["type"] == "ValueError"
    assert "in _fare" in fetch["error"]["stack"]  # still says where
    told = json.dumps(lines) + str(result.error)  # the error goes to the health check
    for private in ("Maria", "4111", "example.com", OLD):
        assert private not in told


@pytest.mark.parametrize("seed", [4, 9, 17, 42])
def test_every_ride_arrives_however_clipper_misbehaves(seed):
    """Each seed lost rides, or ran for over an hour, before a fix."""
    report = simulate(seed)
    assert report.ok, (len(report.missing), report.unexpected[:3], report.longest_run)
