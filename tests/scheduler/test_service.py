"""Tests for the scheduler service."""

from datetime import datetime
from unittest.mock import MagicMock, patch

from clippertv.data.models import User
from clippertv.ingest.clipper import ClipperAuthError, ClipperUnavailable
from clippertv.scheduler.service import IngestionResult, main, run_ingestion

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


def _mock_user_store():
    """Build a mock UserStore with one user."""
    store = MagicMock()
    store.get_all_users_with_credentials.return_value = [_SAMPLE_USER]
    store.decrypt_user_credentials.return_value = {
        "username": "alice@example.com",
        "password": "secret",
    }
    store.get_user_clipper_cards.return_value = []
    return store


@patch("clippertv.data.turso_store.TursoStore")
@patch("clippertv.scheduler.service.download_transactions")
@patch("clippertv.scheduler.service.login")
@patch("clippertv.scheduler.service._build_user_store")
def test_run_ingestion_success(mock_build, mock_login, mock_download, mock_turso):
    """Successful ingestion returns row count."""
    mock_build.return_value = _mock_user_store()
    mock_download.return_value = [{"path": "test.csv", "content": _SAMPLE_CSV}]
    mock_turso.return_value.save_csv_transactions.return_value = 1

    results = run_ingestion(days=30)

    assert len(results) == 1
    assert results[0].account == "alice@example.com"
    assert results[0].new_rows == 1
    assert results[0].error is None


@patch("clippertv.data.turso_store.TursoStore")
@patch("clippertv.scheduler.service.login")
@patch("clippertv.scheduler.service._build_user_store")
def test_run_ingestion_login_failure(mock_build, mock_login, mock_turso):
    """Login failure sets needs_reauth and captures error."""
    store = _mock_user_store()
    mock_build.return_value = store
    mock_login.side_effect = ClipperAuthError("bad credentials")

    results = run_ingestion(days=30)

    assert len(results) == 1
    assert results[0].error == "bad credentials"
    assert results[0].new_rows == 0
    store.set_needs_reauth.assert_called_once_with("user-1", True)


@patch("clippertv.data.turso_store.TursoStore")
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
    store.set_needs_reauth.assert_not_called()


@patch("clippertv.data.turso_store.TursoStore")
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
    store.set_needs_reauth.assert_not_called()


@patch("clippertv.data.turso_store.TursoStore")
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


@patch("clippertv.data.turso_store.TursoStore")
@patch("clippertv.scheduler.service.download_transactions")
@patch("clippertv.scheduler.service.login")
@patch("clippertv.scheduler.service._build_user_store")
def test_run_ingestion_discovers_cards(
    mock_build, mock_login, mock_download, mock_turso
):
    """Ingestion auto-discovers cards from CSV account numbers."""
    store = _mock_user_store()
    mock_build.return_value = store
    mock_download.return_value = [{"path": "test.csv", "content": _SAMPLE_CSV}]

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
