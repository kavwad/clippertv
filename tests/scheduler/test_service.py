"""Tests for the scheduler service."""

from datetime import date, datetime, timedelta
from unittest.mock import MagicMock, patch

import libsql
import pytest

from clippertv.data.db import Database
from clippertv.data.migrate import migrate
from clippertv.data.models import User
from clippertv.ingest.clipper import ClipperAuthError, ClipperUnavailable
from clippertv.scheduler.service import (
    HISTORY_START,
    MAX_CATCHUP_DAYS,
    REAUTH_AFTER_FAILURES,
    IngestionResult,
    lookback_start,
    main,
    run_ingestion,
)

_SAMPLE_USER = User(
    id="user-1",
    email="alice@example.com",
    name=None,
    credentials_encrypted="encrypted-data",
    needs_reauth=False,
    created_at=datetime.now(),
    updated_at=datetime.now(),
)

_SAMPLE_CSV = (
    "ACCOUNT NUMBER,START DATE/TIME,END DATE/TIME,"
    "START LOCATION,END LOCATION,FARE,OPERATOR,PASS,TRIP ID\n"
    "1234,02/28/2026 21:16:16,02/28/2026 22:00:43,"
    "Fruitvale,16th Street / Mission,$5.35,BART,Cash Value,11047705\n"
)


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    """Retries and login spacing wait for real; not in tests."""
    monkeypatch.setattr("clippertv.scheduler.service.time.sleep", lambda s: None)


def _memory_db() -> Database:
    db = Database(lambda: libsql.connect(":memory:"))
    migrate(db.conn)
    return db


def _mock_user_store():
    """Build a mock UserStore with one user."""
    store = MagicMock()
    store.get_all_users_with_credentials.return_value = [_SAMPLE_USER]
    store.decrypt_user_credentials.return_value = {
        "username": "alice@example.com",
        "password": "secret",
    }
    store.get_user_clipper_cards.return_value = []
    store.record_fetch_failure.return_value = 1
    return store


@patch("clippertv.data.db.get_database")
@patch("clippertv.scheduler.service.iter_transactions")
@patch("clippertv.scheduler.service.login")
@patch("clippertv.scheduler.service._build_user_store")
def test_run_ingestion_success(mock_build, mock_login, mock_download, mock_turso):
    """Successful ingestion returns row count."""
    mock_build.return_value = _mock_user_store()
    mock_download.return_value = [_SAMPLE_CSV]
    db = mock_turso.return_value = _memory_db()

    results = run_ingestion(days=30)

    assert len(results) == 1
    assert results[0].account == "alice@example.com"
    assert results[0].new_rows == 1
    assert results[0].error is None
    assert db.execute("SELECT trip_id, fare FROM raw_csv").fetchall() == [
        ("11047705", 5.35)
    ]

    # The derived tables were rebuilt from it.
    assert db.execute("SELECT boardings, fares FROM monthly_totals").fetchall() == [
        (1, 5.35)
    ]

    # The same download again stores nothing new.
    assert run_ingestion(days=30)[0].new_rows == 0


@patch("clippertv.data.db.get_database")
@patch("clippertv.scheduler.service.login")
@patch("clippertv.scheduler.service._build_user_store")
def test_run_ingestion_login_failure(mock_build, mock_login, mock_turso):
    """A turned-away login counts toward asking the user to reconnect; the
    first one in a row is transient."""
    store = _mock_user_store()
    mock_build.return_value = store
    mock_login.side_effect = ClipperAuthError("bad credentials")

    results = run_ingestion(days=30)

    assert len(results) == 1
    assert results[0].error == "bad credentials"
    assert results[0].new_rows == 0
    assert results[0].transient is True
    store.record_fetch_failure.assert_called_once_with(
        "user-1", flag_reauth_at=REAUTH_AFTER_FAILURES
    )

    store.record_fetch_failure.return_value = 2
    assert run_ingestion(days=30)[0].transient is False


@patch("clippertv.data.db.get_database")
@patch("clippertv.scheduler.service.login")
@patch("clippertv.scheduler.service._build_user_store")
def test_run_ingestion_clipper_unavailable_keeps_credentials(
    mock_build, mock_login, mock_turso
):
    """Clipper refusing the request (e.g. 403 on the login page) is not a
    credentials problem: record the error but don't ask for a re-login."""
    store = _mock_user_store()
    mock_build.return_value = store
    mock_login.side_effect = ClipperUnavailable("Could not get login page: 403")

    results = run_ingestion(days=30)

    assert results[0].error == "Could not get login page: 403"
    store.record_fetch_failure.assert_called_once_with("user-1", flag_reauth_at=None)
    store.set_needs_reauth.assert_not_called()


@patch("clippertv.data.db.get_database")
@patch("clippertv.scheduler.service.login")
@patch("clippertv.scheduler.service._build_user_store")
def test_run_ingestion_unexpected_error_keeps_credentials(
    mock_build, mock_login, mock_turso
):
    """A bug or database error fails the account but isn't blamed on the
    user's Clipper password."""
    store = _mock_user_store()
    mock_build.return_value = store
    mock_login.side_effect = KeyError("csrf")

    results = run_ingestion(days=30)

    assert results[0].error == "KeyError: 'csrf'"
    assert results[0].transient is False
    store.set_needs_reauth.assert_not_called()
    store.record_fetch_failure.assert_not_called()


@patch("clippertv.data.db.get_database")
@patch("clippertv.scheduler.service._build_user_store")
def test_run_ingestion_undecryptable_credentials_count_as_failure(
    mock_build, mock_turso
):
    """A user whose credentials can't be decrypted is a failed account, so the
    health check doesn't report a clean run."""
    store = _mock_user_store()
    store.decrypt_user_credentials.return_value = None
    mock_build.return_value = store

    results = run_ingestion(days=30)

    assert [r.error for r in results] == ["could not decrypt stored credentials"]


@patch("clippertv.scheduler.service.login")
@patch("clippertv.scheduler.service._build_user_store")
def test_run_ingestion_dry_run(mock_build, mock_login):
    """Dry run validates login but skips download and store."""
    mock_build.return_value = _mock_user_store()

    results = run_ingestion(dry_run=True)

    assert len(results) == 1
    assert results[0].new_rows == 0
    assert results[0].error is None
    mock_login.assert_called_once()


@patch("clippertv.scheduler.service._build_user_store")
def test_run_ingestion_no_users(mock_build):
    """No users with credentials returns empty results."""
    store = MagicMock()
    store.get_all_users_with_credentials.return_value = []
    mock_build.return_value = store

    results = run_ingestion()
    assert results == []


@patch("clippertv.data.db.get_database")
@patch("clippertv.scheduler.service.iter_transactions")
@patch("clippertv.scheduler.service.login")
@patch("clippertv.scheduler.service._build_user_store")
def test_run_ingestion_discovers_cards(
    mock_build, mock_login, mock_download, mock_turso
):
    """Ingestion auto-discovers cards from CSV account numbers."""
    store = _mock_user_store()
    mock_build.return_value = store
    mock_download.return_value = [_SAMPLE_CSV]
    mock_turso.return_value = _memory_db()

    run_ingestion(days=30)

    store.discover_and_sync_cards.assert_called_once_with("user-1", ["1234"])


@patch("clippertv.scheduler.service.run_ingestion")
def test_cli_exit_code_success(mock_run):
    """CLI returns 0 when all accounts succeed."""
    mock_run.return_value = [IngestionResult(account="alice@example.com", new_rows=5)]
    assert main(["--days", "7"]) == 0


@patch("clippertv.scheduler.service.run_ingestion")
def test_cli_exit_code_failure(mock_run):
    """CLI returns 1 when any account fails."""
    mock_run.return_value = [
        IngestionResult(account="alice@example.com", new_rows=0, error="timeout"),
    ]
    assert main(["--days", "7"]) == 1


@patch("clippertv.scheduler.service._start_run", return_value=None)
@patch("clippertv.data.db.get_database")
@patch("clippertv.scheduler.service.iter_transactions")
@patch("clippertv.scheduler.service.login")
@patch("clippertv.scheduler.service._build_user_store")
def test_store_failure_fails_only_that_account(
    mock_build, mock_login, mock_download, mock_db, _no_run_log
):
    """An unknown file or a database error fails one account, not the run."""
    store = _mock_user_store()
    other = User(
        id="user-2",
        email="bob@example.com",
        name=None,
        credentials_encrypted="encrypted-data",
        needs_reauth=False,
        created_at=datetime.now(),
        updated_at=datetime.now(),
    )
    # Fetched before, so no first-import rebuilds along the way.
    users = [
        u.model_copy(update={"last_fetched_at": datetime.now()})
        for u in (_SAMPLE_USER, other)
    ]
    store.get_all_users_with_credentials.return_value = users
    mock_build.return_value = store
    mock_download.side_effect = [
        ["not,a,clipper,csv\n1,2,3,4\n"],
        [_SAMPLE_CSV],
    ]
    broken = MagicMock()
    broken.transaction.side_effect = RuntimeError("database is down")
    first, second = _memory_db(), _memory_db()
    mock_db.side_effect = [first, second, second]

    results = run_ingestion(days=30)

    assert results[0].error and "ride history has no" in results[0].error
    assert results[1].error is None
    assert [r.new_rows for r in results] == [0, 1]

    mock_download.side_effect = [
        [_SAMPLE_CSV],
        [_SAMPLE_CSV],
    ]
    healthy = _memory_db()
    mock_db.side_effect = [broken, healthy, healthy]

    results = run_ingestion(days=30)

    assert results[0].error == "RuntimeError: database is down"
    assert results[1].error is None
    assert results[1].new_rows == 1


def test_a_ride_corrected_later_updates_raw_csv():
    from clippertv.ingest.clipper import parse_csv
    from clippertv.ingest.pipeline import store_rides

    db = _memory_db()
    no_start = _SAMPLE_CSV.replace("02/28/2026 21:16:16", "N/A")
    first = store_rides(db, parse_csv(no_start))
    assert (first.new, first.updated) == (1, 0)

    fixed = _SAMPLE_CSV.replace("$5.35", "$4.35")
    second = store_rides(db, parse_csv(fixed))
    assert (second.new, second.updated) == (0, 1)
    assert db.execute("SELECT fare FROM raw_csv").fetchone()[0] == 4.35


@patch("clippertv.data.db.get_database")
@patch("clippertv.scheduler.service.iter_transactions")
@patch("clippertv.scheduler.service.login")
@patch("clippertv.scheduler.service._build_user_store")
def test_a_failed_rebuild_fails_the_run(mock_build, mock_login, mock_download, mock_db):
    mock_build.return_value = _mock_user_store()
    mock_download.return_value = [_SAMPLE_CSV]
    mock_db.return_value = _memory_db()

    with patch("clippertv.derive.rebuild.rebuild", side_effect=RuntimeError("boom")):
        results = run_ingestion(days=30)

    assert [(r.account, r.error) for r in results] == [
        ("alice@example.com", None),
        ("(rebuild)", "RuntimeError: boom"),
    ]


@patch("clippertv.data.db.get_database")
@patch("clippertv.scheduler.service.iter_transactions")
@patch("clippertv.scheduler.service.login")
@patch("clippertv.scheduler.service._build_user_store")
def test_a_rebuild_that_collides_once_is_retried(
    mock_build, mock_login, mock_download, mock_db
):
    mock_build.return_value = _mock_user_store()
    mock_download.return_value = [_SAMPLE_CSV]
    mock_db.return_value = _memory_db()

    with patch(
        "clippertv.derive.rebuild.rebuild",
        side_effect=[RuntimeError("busy")] + [None] * 10,
    ) as rebuild:
        results = run_ingestion(days=30)

    assert rebuild.call_count >= 2
    assert [r.error for r in results] == [None]


@patch("clippertv.data.db.get_database")
@patch("clippertv.scheduler.service.iter_transactions")
@patch("clippertv.scheduler.service.login")
@patch("clippertv.scheduler.service._build_user_store")
def test_a_successful_fetch_is_recorded(mock_build, mock_login, mock_download, mock_db):
    store = _mock_user_store()
    mock_build.return_value = store
    mock_download.return_value = [_SAMPLE_CSV]
    mock_db.return_value = _memory_db()

    run_ingestion(days=7)

    store.record_fetch_success.assert_called_once()
    assert store.record_fetch_success.call_args.args[0] == "user-1"


@patch("clippertv.scheduler.service.login")
@patch("clippertv.scheduler.service._build_user_store")
def test_flagged_users_wait_for_the_weekly_run(mock_build, mock_login):
    """A user asked to reconnect isn't logged in every day (lockouts)."""
    store = _mock_user_store()
    flagged = _SAMPLE_USER.model_copy(update={"needs_reauth": True})
    store.get_all_users_with_credentials.return_value = [flagged]
    mock_build.return_value = store

    assert run_ingestion(days=7, retry_flagged=False) == []
    mock_login.assert_not_called()

    run_ingestion(days=7, dry_run=True, retry_flagged=True)
    mock_login.assert_called_once()


@patch("clippertv.data.db.get_database")
@patch("clippertv.scheduler.service.iter_transactions")
@patch("clippertv.scheduler.service.login")
@patch("clippertv.scheduler.service._build_user_store")
def test_download_reaches_back_to_the_last_fetch(
    mock_build, mock_login, mock_download, mock_db
):
    store = _mock_user_store()
    stale = _SAMPLE_USER.model_copy(update={"last_fetched_at": datetime(2000, 1, 1)})
    store.get_all_users_with_credentials.return_value = [stale]
    mock_build.return_value = store
    mock_download.return_value = []
    mock_db.return_value = _memory_db()

    run_ingestion(days=7)

    start = date.fromisoformat(mock_download.call_args.args[1])
    assert (date.today() - start).days == MAX_CATCHUP_DAYS


def test_lookback_start():
    today = date(2026, 12, 19)
    # Fetched yesterday: the usual window.
    assert lookback_start(today, 7, datetime(2026, 12, 18, 13)) == date(2026, 12, 12)
    # Last fetched ten days ago: back to the day before it.
    assert lookback_start(today, 7, datetime(2026, 12, 9, 13)) == date(2026, 12, 8)
    # Never fetched: all of Clipper's history.
    assert lookback_start(today, 7, None) == HISTORY_START
    # A long gap is capped.
    assert lookback_start(today, 7, datetime(2020, 1, 1)) == date(2026, 10, 15)
    # Not for a rider who just reconnected: the whole gap is fetched.
    gap = lookback_start(today, 7, datetime(2026, 3, 2), capped=False)
    assert gap == date(2026, 3, 1)
    assert lookback_start(today, 7, datetime(2020, 1, 1), capped=False) == HISTORY_START
    # A longer window asked for by hand is honoured, not capped.
    assert lookback_start(today, 90, datetime(2020, 1, 1)) == date(2026, 9, 20)


@patch("clippertv.data.db.get_database")
@patch("clippertv.scheduler.service.iter_transactions")
@patch("clippertv.scheduler.service.login")
@patch("clippertv.scheduler.service._build_user_store")
def test_rows_seen_and_newest_ride_are_reported_and_logged(
    mock_build, mock_login, mock_download, mock_db
):
    """A rerun stores nothing new but still says what Clipper sent."""
    import json

    mock_build.return_value = _mock_user_store()
    mock_download.return_value = [_SAMPLE_CSV]
    db = mock_db.return_value = _memory_db()

    run_ingestion(days=7, trigger="daily")
    again = run_ingestion(days=7, trigger="manual")[0]

    assert (again.new_rows, again.seen_rows) == (0, 1)
    assert again.newest == {"1234": "2026-02-28T21:16:16"}
    runs = db.execute(
        "SELECT trigger, status, accounts, new_rows, failures, detail"
        " FROM ingest_runs ORDER BY id"
    ).fetchall()
    assert [r[:5] for r in runs] == [
        ("daily", "ok", 1, 1, 0),
        ("manual", "ok", 1, 0, 0),
    ]
    detail = json.loads(runs[1][5])
    assert detail[0]["user_id"] == "user-1"
    assert detail[0]["seen_rows"] == 1
    assert "account" not in detail[0]  # no emails in the log


@patch("clippertv.data.db.get_database")
@patch("clippertv.scheduler.service._build_user_store")
def test_a_crashed_run_is_logged(mock_build, mock_db):
    db = mock_db.return_value = _memory_db()
    mock_build.side_effect = RuntimeError("no store")

    with pytest.raises(RuntimeError):
        run_ingestion(days=7)
    assert db.execute("SELECT status FROM ingest_runs").fetchall() == [("crashed",)]


@patch("clippertv.scheduler.service.login")
@patch("clippertv.scheduler.service._build_user_store")
def test_only_runs_one_user(mock_build, mock_login):
    store = _mock_user_store()
    other = _SAMPLE_USER.model_copy(
        update={"id": "user-2", "email": "bob@example.com", "needs_reauth": True}
    )
    store.get_all_users_with_credentials.return_value = [_SAMPLE_USER, other]
    mock_build.return_value = store

    results = run_ingestion(dry_run=True, only="BOB")

    # A flagged user named by hand is tried anyway.
    assert [r.user_id for r in results] == ["user-2"]
    with pytest.raises(ValueError, match="matches 0 user"):
        run_ingestion(dry_run=True, only="nobody")


@patch("clippertv.data.db.get_database")
@patch("clippertv.scheduler.service.iter_transactions")
@patch("clippertv.scheduler.service.login")
@patch("clippertv.scheduler.service._build_user_store")
def test_a_clipper_hiccup_is_retried_in_the_same_run(
    mock_build, mock_login, mock_download, mock_db
):
    """Clipper failing once costs a retry, not a day, and counts once."""
    store = _mock_user_store()
    mock_build.return_value = store
    mock_download.side_effect = [ClipperUnavailable("503"), [_SAMPLE_CSV]]
    mock_db.return_value = _memory_db()

    results = run_ingestion(days=7)

    assert [(r.error, r.new_rows) for r in results] == [(None, 1)]
    store.record_fetch_failure.assert_called_once()
    store.record_fetch_success.assert_called_once()


@patch("clippertv.scheduler.service._store_downloads")
@patch("clippertv.scheduler.service.iter_transactions")
@patch("clippertv.scheduler.service.login")
@patch("clippertv.scheduler.service._build_user_store")
def test_a_retry_that_fails_on_our_side_reports_that(
    mock_build, mock_login, mock_download, mock_store
):
    """A storage error on the retry isn't hidden behind Clipper's hiccup."""
    store = _mock_user_store()
    store.record_fetch_failure.return_value = 1  # first failure: transient
    mock_build.return_value = store
    mock_download.side_effect = [ClipperUnavailable("503"), [_SAMPLE_CSV]]
    mock_store.side_effect = RuntimeError("database is locked")

    results = run_ingestion(days=7)

    assert len(results) == 1
    assert results[0].error == "RuntimeError: database is locked"
    assert not results[0].transient  # the health check must fail
    store.record_fetch_failure.assert_called_once()


def test_cli_rejects_dry_run_with_files(tmp_path):
    with pytest.raises(SystemExit):
        main(["--file", str(tmp_path / "rides.csv"), "--dry-run"])


@patch("clippertv.scheduler.service.login")
@patch("clippertv.scheduler.service._build_user_store")
def test_a_refused_login_is_not_retried(mock_build, mock_login):
    mock_build.return_value = _mock_user_store()
    mock_login.side_effect = ClipperAuthError("didn't accept")

    run_ingestion(days=7)

    assert mock_login.call_count == 1  # no second try of a wrong password


@patch("clippertv.data.db.get_database")
def test_ingest_files_stores_and_logs(mock_db, tmp_path):
    from clippertv.scheduler.service import ingest_files

    db = mock_db.return_value = _memory_db()
    path = tmp_path / "rides.csv"
    path.write_text(_SAMPLE_CSV)

    results = ingest_files([str(path)])

    assert [(r.seen_rows, r.new_rows) for r in results] == [(1, 1)]
    assert db.execute("SELECT trigger, status FROM ingest_runs").fetchall() == [
        ("file", "ok")
    ]


_NEW_AGENCY_CSV = _SAMPLE_CSV + (
    "1234,03/01/2026 08:00:00,N/A,Pleasant Hill,N/A,$2.50,County Connection,"
    "Youth Value,11047706\n"
    "1234,03/01/2026 18:00:00,N/A,Walnut Creek,N/A,$2.50,County Connection,"
    "Youth Value,11047707\n"
)


@patch("clippertv.data.db.get_database")
@patch("clippertv.scheduler.service.iter_transactions")
@patch("clippertv.scheduler.service.login")
@patch("clippertv.scheduler.service._build_user_store")
def test_an_operator_or_pass_is_reported_the_first_time_only(
    mock_build, mock_login, mock_download, mock_db
):
    import json

    mock_build.return_value = _mock_user_store()
    db = mock_db.return_value = _memory_db()

    mock_download.return_value = [_SAMPLE_CSV]
    first = run_ingestion(days=7)[0]
    assert first.first_sightings == ["operator 'BART'", "pass 'Cash Value'"]

    mock_download.return_value = [_NEW_AGENCY_CSV]
    second = run_ingestion(days=7)[0]
    assert second.new_operators == ["County Connection"]
    assert second.new_passes == ["Youth Value"]
    detail = json.loads(
        db.execute("SELECT detail FROM ingest_runs ORDER BY id DESC").fetchone()[0]
    )
    assert detail[0]["new_operators"] == ["County Connection"]

    assert run_ingestion(days=7)[0].first_sightings == []


@patch("clippertv.data.db.get_database")
@patch("clippertv.scheduler.service.iter_transactions")
@patch("clippertv.scheduler.service.login")
@patch("clippertv.scheduler.service._build_user_store")
def test_first_import_reaches_back_to_history_start(
    mock_build, mock_login, mock_download, mock_turso
):
    """A never-fetched user gets everything since 2023, chunks spaced out."""
    mock_build.return_value = _mock_user_store()
    mock_download.return_value = [_SAMPLE_CSV]
    mock_turso.return_value = _memory_db()

    run_ingestion(days=7, retry_after=-1)

    assert mock_download.call_args.args[1] == HISTORY_START.isoformat()
    assert mock_download.call_args.kwargs["pause"] > 0
    assert mock_download.call_args.kwargs["chunk_days"] > 30


@pytest.mark.parametrize(
    ("has_rides", "first_fetched_days_ago", "days", "whole_history"),
    [
        (False, 1, 7, True),  # nothing yet: Clipper may only be late
        (True, 1, 7, False),
        (False, 30, 7, False),  # still nothing after weeks: not every day
        (False, 30, 65, True),  # but on the weekly run
    ],
)
@patch("clippertv.data.db.get_database")
@patch("clippertv.scheduler.service.iter_transactions")
@patch("clippertv.scheduler.service.login")
@patch("clippertv.scheduler.service._build_user_store")
def test_an_empty_first_import_is_asked_for_again(
    mock_build,
    mock_login,
    mock_download,
    mock_turso,
    has_rides,
    first_fetched_days_ago,
    days,
    whole_history,
):
    """Clipper can send an empty history, then all of it hours later."""
    store = _mock_user_store()
    now = datetime.now()
    user = _SAMPLE_USER.model_copy(
        update={
            "last_fetched_at": now,
            "news_from": now - timedelta(days=first_fetched_days_ago),
        }
    )
    store.get_all_users_with_credentials.return_value = [user]
    store.has_clipper_rides.return_value = has_rides
    mock_build.return_value = store
    mock_download.return_value = [_SAMPLE_CSV]
    mock_turso.return_value = _memory_db()

    run_ingestion(days=days, retry_after=-1)

    asked_from = mock_download.call_args.args[1]
    assert (asked_from == HISTORY_START.isoformat()) is whole_history
    assert mock_download.call_args.kwargs["newest_first"] is whole_history


@patch("clippertv.data.db.get_database")
@patch("clippertv.scheduler.service.iter_transactions")
@patch("clippertv.scheduler.service.login")
@patch("clippertv.scheduler.service._build_user_store")
def test_run_ingestion_user_id(mock_build, mock_login, mock_download, mock_turso):
    """user_id runs just that user, even one waiting on a re-login."""
    other = _SAMPLE_USER.model_copy(update={"id": "user-2", "needs_reauth": True})
    store = _mock_user_store()
    store.get_all_users_with_credentials.return_value = [_SAMPLE_USER, other]
    mock_build.return_value = store
    mock_download.return_value = [_SAMPLE_CSV]
    mock_turso.return_value = _memory_db()

    results = run_ingestion(user_id="user-2", retry_flagged=False)

    assert [r.user_id for r in results] == ["user-2"]
    with pytest.raises(ValueError):
        run_ingestion(user_id="nobody")


@patch("clippertv.scheduler.service._rebuild", return_value=None)
@patch("clippertv.data.db.get_database")
@patch("clippertv.scheduler.service.iter_transactions")
@patch("clippertv.scheduler.service.login")
@patch("clippertv.scheduler.service._build_user_store")
def test_first_import_stores_newest_first_and_rebuilds_along_the_way(
    mock_build, mock_login, mock_iter, mock_db, mock_rebuild
):
    store = _mock_user_store()
    mock_build.return_value = store
    db = mock_db.return_value = _memory_db()

    def chunks(*args, **kwargs):
        for n in range(7):
            yield _SAMPLE_CSV.replace("11047705", f"trip-{n}")
        raise ClipperUnavailable("Clipper fell over")

    mock_iter.side_effect = chunks
    [result] = run_ingestion(days=7, retry_after=-1)

    assert mock_iter.call_args.kwargs["newest_first"] is True
    # Failed on Clipper's side, but the seven months it sent are kept.
    assert result.retryable and result.seen_rows == 7
    assert db.execute("SELECT COUNT(*) FROM raw_csv").fetchone()[0] == 7
    store.record_fetch_success.assert_not_called()
    # After chunks 1, 3 and 6, then once at the end of the run.
    assert mock_rebuild.call_count == 4


@patch("clippertv.scheduler.service.login")
@patch("clippertv.scheduler.service._build_user_store")
def test_a_user_who_left_since_the_run_started_is_skipped(mock_build, mock_login):
    store = _mock_user_store()
    store.get_user_by_id.return_value = None  # deleted their account
    mock_build.return_value = store

    [result] = run_ingestion(days=7, dry_run=True)

    assert result.error is None
    mock_login.assert_not_called()


def test_cards_are_not_added_for_a_deleted_user():
    from clippertv.auth.crypto import CredentialEncryption
    from clippertv.data.user_store import UserStore

    store = UserStore(
        client=_memory_db(),
        crypto=CredentialEncryption(CredentialEncryption.generate_key()),
    )
    assert store.discover_and_sync_cards("gone", ["100000000001"]) == []
    assert store.get_user_clipper_cards("gone", include_hidden=True) == []
