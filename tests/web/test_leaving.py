"""Disconnecting Clipper and deleting an account."""

import libsql
import pytest
from fastapi.testclient import TestClient

from clippertv.auth.crypto import CredentialEncryption
from clippertv.data.migrate import migrate
from clippertv.data.queries import QueryLayer
from clippertv.data.user_store import UserStore
from clippertv.web import auth as web_auth
from clippertv.web.cf_access import HEADER_NAME, AccessVerifier
from clippertv.web.deps import get_queries, get_user_store
from clippertv.web.main import app

MINE, SHARED, THEIRS = "100000000001", "100000000002", "100000000003"


@pytest.fixture
def conn():
    conn = libsql.connect(":memory:")
    migrate(conn)
    return conn


@pytest.fixture
def store(conn, monkeypatch):
    store = UserStore(
        client=conn, crypto=CredentialEncryption(CredentialEncryption.generate_key())
    )
    app.dependency_overrides[get_user_store] = lambda: store
    app.dependency_overrides[get_queries] = lambda: QueryLayer(conn)
    monkeypatch.setattr(web_auth.EnvConfig, "CF_ACCESS_TEAM_DOMAIN", "t.example")
    monkeypatch.setattr(web_auth.EnvConfig, "CF_ACCESS_AUD", "aud")
    monkeypatch.setattr(AccessVerifier, "email_from_token", lambda _self, t: t)
    yield store
    app.dependency_overrides.clear()


def _client(user):
    return TestClient(
        app,
        headers={HEADER_NAME: user.email, "Sec-Fetch-Site": "same-origin"},
        follow_redirects=False,
    )


def _ride(conn, trip_id, account):
    conn.execute(
        "INSERT INTO raw_csv (trip_id, account_number, start_datetime, fare,"
        " operator) VALUES (?, ?, '2026-03-01T08:00:00', 3.0, 'Muni')",
        [trip_id, account],
    )
    conn.execute(
        "INSERT INTO monthly_totals VALUES (?, '2026-03', 'Muni Bus', 1, 1, 3, 0, 0)",
        [account],
    )
    conn.commit()


def _count(conn, table, account):
    return conn.execute(
        f"SELECT COUNT(*) FROM {table} WHERE account_number = ?", [account]
    ).fetchone()[0]


def test_disconnect_forgets_the_login_but_keeps_the_dashboard(conn, store):
    me = store.create_user("me@example.com")
    store.set_clipper_credentials(me.id, "me@example.com", "pw")
    store.discover_and_sync_cards(me.id, [MINE])
    _ride(conn, "t1", MINE)
    client = _client(me)

    row = client.post("/settings/clipper/disconnect")
    assert row.status_code == 200
    assert 'id="clipper-account" open' in row.text and "Not connected" in row.text
    assert store.get_user_by_id(me.id).credentials_encrypted is None
    assert store.get_all_users_with_credentials() == []
    # Cards and rides stay, and so does the dashboard.
    assert client.get("/").status_code == 200
    assert _count(conn, "raw_csv", MINE) == 1


def test_delete_needs_the_word(conn, store):
    me = store.create_user("me@example.com")
    resp = _client(me).post("/settings/delete-account", data={"confirm": "yes"})
    assert "to confirm" in resp.text
    assert store.get_user_by_id(me.id) is not None


def test_delete_removes_user_cards_shares_and_own_rides(conn, store):
    me = store.create_user("me@example.com")
    friend = store.create_user("friend@example.com")
    store.discover_and_sync_cards(me.id, [MINE, SHARED])
    store.discover_and_sync_cards(friend.id, [SHARED, THEIRS])
    for i, account in enumerate((MINE, SHARED, THEIRS)):
        _ride(conn, f"t{i}", account)
    store.invite_to_compare(me, friend.email)
    store.invite_to_compare(friend, me.email)  # accepts mine

    resp = _client(me).post("/settings/delete-account", data={"confirm": "delete"})

    assert resp.headers["HX-Redirect"] == "/cdn-cgi/access/logout"
    assert store.get_user_by_id(me.id) is None
    assert store.get_user_clipper_cards(me.id, include_hidden=True) == []
    assert store.get_links(friend) == []
    assert _count(conn, "raw_csv", MINE) == 0
    assert _count(conn, "monthly_totals", MINE) == 0
    # A card the friend also has keeps its rides for them.
    assert _count(conn, "raw_csv", SHARED) == 1
    assert _count(conn, "raw_csv", THEIRS) == 1
