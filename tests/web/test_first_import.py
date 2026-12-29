"""Connecting Clipper starts the first import; the empty dashboard says so."""

from datetime import UTC, date, datetime, timedelta
from unittest.mock import patch

import libsql
import pytest
from fastapi.testclient import TestClient

from clippertv.auth.crypto import CredentialEncryption
from clippertv.data.db import Database
from clippertv.data.migrate import migrate
from clippertv.data.queries import QueryLayer
from clippertv.data.user_store import UserStore
from clippertv.derive.rebuild import rebuild
from clippertv.ingest.clipper import AccountCard
from clippertv.scheduler.first_import import (
    request_first_import,
    retry_empty_histories,
)
from clippertv.web import auth as web_auth
from clippertv.web.cf_access import HEADER_NAME, AccessVerifier
from clippertv.web.deps import get_queries, get_user_store
from clippertv.web.main import app
from clippertv.web.routes import _import_line


def test_request_first_import_is_a_no_op_off_modal():
    # Tests run locally, where nothing is spawned.
    assert request_first_import("user-1") is False


def test_request_first_import_survives_a_spawn_failure():
    with (
        patch("modal.is_local", return_value=False),
        patch("modal.Function.from_name", side_effect=RuntimeError("no app")),
    ):
        assert request_first_import("user-1") is False


def test_request_first_import_spawns_on_modal():
    with (
        patch("modal.is_local", return_value=False),
        patch("modal.Function.from_name") as from_name,
    ):
        assert request_first_import("user-1") is True
    from_name.assert_called_once_with("clippertv", "first_import")
    from_name.return_value.spawn.assert_called_once_with("user-1")


@pytest.fixture
def store(monkeypatch):
    conn = libsql.connect(":memory:")
    migrate(conn)
    store = UserStore(
        client=conn, crypto=CredentialEncryption(CredentialEncryption.generate_key())
    )
    app.dependency_overrides[get_user_store] = lambda: store
    app.dependency_overrides[get_queries] = lambda: QueryLayer(Database(lambda: conn))
    monkeypatch.setattr(web_auth.EnvConfig, "CF_ACCESS_TEAM_DOMAIN", "t.example")
    monkeypatch.setattr(web_auth.EnvConfig, "CF_ACCESS_AUD", "aud")
    monkeypatch.setattr(AccessVerifier, "email_from_token", lambda _self, t: t)
    yield store
    app.dependency_overrides.clear()


def _client(user) -> TestClient:
    return TestClient(
        app, headers={HEADER_NAME: user.email, "Sec-Fetch-Site": "same-origin"}
    )


@patch("clippertv.web.settings_routes.request_first_import")
@patch(
    "clippertv.web.settings_routes.validate_and_discover",
    return_value=[AccountCard("1")],
)
def test_connecting_starts_the_first_import(_validate, start, store):
    user = store.create_user("a@example.com")
    client = _client(user)
    form = {"clipper_email": "c@example.com", "clipper_password": "pw"}

    assert client.post("/settings/clipper", data=form).status_code == 200
    start.assert_called_once_with(user.id)

    # Nothing came, but Clipper has a card for them now: the whole history again.
    start.reset_mock()
    store.record_fetch_success(user.id, datetime.now(UTC))
    assert client.post("/settings/clipper", data=form).status_code == 200
    start.assert_called_once_with(user.id)
    assert store.get_user_by_id(user.id).last_fetched_at is None

    # Reconnecting once rides have been fetched leaves it to the daily run.
    start.reset_mock()
    _add_ride(store, "1")
    store.record_fetch_success(user.id, datetime.now(UTC))
    assert client.post("/settings/clipper", data=form).status_code == 200
    start.assert_not_called()


def _add_ride(store, account: str) -> None:
    store.client.execute(
        "INSERT INTO raw_csv (trip_id, account_number, start_datetime, operator)"
        " VALUES ('ride', ?, '2026-11-03T08:00:00', 'Muni')",
        [account],
    )
    store.client.commit()


def test_an_empty_history_is_asked_for_again_at_growing_gaps(store):
    """15 minutes after the first import, then 30, an hour, ... for a day."""
    user = store.create_user("a@example.com")
    store.set_clipper_credentials(user.id, "c@example.com", "pw")
    began = datetime(2026, 12, 29, 8, 0)
    tried = []
    with patch(
        "clippertv.scheduler.first_import.request_first_import", return_value=True
    ) as start:
        assert retry_empty_histories(store, began) == []  # still importing
        store.record_fetch_success(user.id, began)
        for n in range(1, 4 * 48):
            now = began + timedelta(minutes=15 * n)
            if retry_empty_histories(store, now):
                tried.append(15 * n)
                store.record_fetch_success(user.id, now)
    assert tried == [15, 30, 60, 120, 240, 480, 960]
    start.assert_called_with(user.id)


def test_a_history_is_not_asked_for_again_once_rides_are_in(store):
    user = store.create_user("a@example.com")
    store.set_clipper_credentials(user.id, "c@example.com", "pw")
    began = datetime(2026, 12, 29, 8, 0)
    later = began + timedelta(hours=1)
    store.record_fetch_success(user.id, began)
    with patch(
        "clippertv.scheduler.first_import.request_first_import", return_value=True
    ):
        # Clipper failed the last try: the morning run has the next one.
        store.record_fetch_failure(user.id, flag_reauth_at=None)
        assert retry_empty_histories(store, later) == []
        store.clear_fetch_failures(user.id)
        assert retry_empty_histories(store, later) == [user.id]

        store.discover_and_sync_cards(user.id, ["900"])
        assert retry_empty_histories(store, later) == [user.id]  # a card, no rides
        _add_ride(store, "900")
        assert retry_empty_histories(store, later) == []


def test_empty_dashboard_says_the_import_is_running(store):
    user = store.create_user("a@example.com")
    store.set_clipper_credentials(user.id, "c@example.com", "pw")

    page = _client(user).get("/").text
    assert "Your rides are on their way" in page

    store.record_fetch_success(user.id, datetime.now(UTC))
    assert "Your rides are on their way" not in _client(user).get("/").text


@patch("clippertv.web.settings_routes.request_first_import")
@patch("clippertv.web.settings_routes.validate_and_discover", return_value=[])
def test_connecting_without_recent_cards_still_goes_to_the_dashboard(
    _validate, start, store
):
    # No rides in the last 30 days, but the import reaches back to 2023.
    user = store.create_user("a@example.com")
    form = {"clipper_email": "c@example.com", "clipper_password": "pw"}
    resp = _client(user).post("/settings/clipper", data=form)
    assert resp.headers["HX-Redirect"] == "/"
    start.assert_called_once_with(user.id)

    # Already imported: nothing to go and watch, so only the row changes.
    store.record_fetch_success(user.id, datetime.now(UTC))
    resp = _client(user).post("/settings/clipper", data=form)
    assert resp.headers["HX-Retarget"] == "#clipper-account"
    assert "Connected as c@example.com" in resp.text


def test_import_status_and_stalled_state(store):
    user = store.create_user("a@example.com")
    store.set_clipper_credentials(user.id, "c@example.com", "pw")
    client = _client(user)
    status = client.get("/api/freshness").json()
    assert (status["state"], status["back_to"]) == ("running", None)
    assert 'data-import="running" data-back-to=""' in client.get("/").text

    store.record_fetch_failure(user.id, flag_reauth_at=None)
    assert client.get("/api/freshness").json()["state"] == "stalled"
    page = client.get("/").text
    assert "Clipper isn't answering" in page
    assert 'data-import="stalled"' in page

    store.record_fetch_success(user.id, datetime.now(UTC))
    assert client.get("/api/freshness").json()["state"] is None


def test_no_rides_found_mentions_bank_cards(store):
    user = store.create_user("a@example.com")
    store.set_clipper_credentials(user.id, "c@example.com", "pw")
    now = datetime.now(UTC)
    store.record_fetch_success(user.id, now)
    page = _client(user).get("/").text
    assert "Clipper hasn't sent any rides yet" in page
    assert "Tap a bank card or phone instead?" in page

    store.client.execute(
        "UPDATE users SET news_from = ?", [f"{now - timedelta(days=2):%F %T}"]
    )
    page = _client(user).get("/").text
    assert "No rides found" in page
    assert "Tap a bank card or phone instead?" in page


def test_an_empty_import_says_what_clipper_lists(store):
    """Only what the account page showed: no card, a card, or nothing known."""
    user = store.create_user("a@example.com")
    store.set_clipper_credentials(user.id, "c@example.com", "pw")
    store.record_fetch_success(user.id, datetime.now(UTC))
    store.sync_listed_cards(user.id, [])
    page = _client(user).get("/").text
    assert "There's no card in your Clipper account" in page
    assert "Tap a bank card or phone instead?" in page

    store.sync_listed_cards(user.id, [AccountCard("900", "Work")])
    page = _client(user).get("/").text
    assert "Clipper hasn't sent any rides yet" in page
    assert "Clipper lists your card, but no rides came back" in page

    store.sync_listed_cards(user.id, [AccountCard("900"), AccountCard("901")])
    store.client.execute("UPDATE users SET news_from = '2026-01-01 00:00:00'")
    page = _client(user).get("/").text
    assert "Clipper lists your cards, but hasn't sent us any rides" in page


def test_banner_while_older_rides_arrive(store):
    user = store.create_user("a@example.com")
    store.set_clipper_credentials(user.id, "c@example.com", "pw")
    store.discover_and_sync_cards(user.id, ["900"])
    store.client.execute(
        "INSERT INTO raw_csv (trip_id, account_number, start_datetime,"
        " start_location, fare, operator, last_seen)"
        " VALUES ('t1', '900', '2026-11-03T08:00:00', 'Castro', 3.0, 'Muni',"
        " '2026-12-19 10:00:00')"
    )
    store.client.commit()
    conn = store.client
    rebuild(Database(lambda: conn))

    client = _client(user)
    page = client.get("/").text
    assert "Older rides are rolling in: back to November 2026" in page
    # Only part of last month is in so far, so nothing is compared with it.
    assert "vs. Oct" not in page
    assert 'data-import="running" data-back-to="2026-11"' in page
    status = client.get("/api/freshness").json()
    assert (status["state"], status["back_to"]) == ("running", "2026-11")


def test_a_new_rider_is_welcomed_with_the_connect_form(store):
    user = store.create_user("a@example.com")
    response = _client(user).get("/", follow_redirects=False)
    assert response.status_code == 200
    assert "Welcome" in response.text and "clipper_password" in response.text
    assert "/settings#bank-cards" in response.text


@patch("clippertv.web.settings_routes.request_first_import", return_value=True)
def test_a_stalled_import_can_be_tried_again(start, store):
    user = store.create_user("a@example.com")
    store.set_clipper_credentials(user.id, "c@example.com", "pw")
    client = _client(user)
    # Under way already: nothing more to start.
    client.post("/settings/clipper/retry")
    start.assert_not_called()

    store.record_fetch_failure(user.id, flag_reauth_at=None)
    assert "Try again" in client.get("/").text
    page = client.post("/settings/clipper/retry").text
    start.assert_called_once_with(user.id)
    assert "Your rides are on their way" in page

    # If it can't be started, the page says so rather than waiting for it.
    start.return_value = False
    store.record_fetch_failure(user.id, flag_reauth_at=None)
    assert "Try again" in client.post("/settings/clipper/retry").text


@patch("clippertv.web.settings_routes.request_first_import", return_value=True)
def test_a_refused_password_is_changed_not_retried(start, store):
    user = store.create_user("a@example.com")
    store.set_clipper_credentials(user.id, "c@example.com", "pw")
    store.record_fetch_failure(user.id, flag_reauth_at=1)
    page = _client(user).post("/settings/clipper/retry").text
    start.assert_not_called()
    assert "Update password" in page and "Try again" not in page


def test_import_line_runs_from_today_to_2023():
    today = date(2026, 12, 25)
    assert _import_line(None, today)["at"] == 0
    assert _import_line("2023-01", today)["at"] == 100
    line = _import_line("2025-01", today)
    assert line["at"] == 50
    assert [s["label"] for s in line["stops"]] == [2026, 2025, 2024, 2023]
