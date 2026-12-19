"""End-to-end tests for comparison sharing through the web routes."""

import libsql
import pytest
from fastapi.testclient import TestClient

from clippertv.auth.crypto import CredentialEncryption
from clippertv.data.queries import QueryLayer
from clippertv.data.schema import create_tables, seed_category_rules
from clippertv.data.user_store import UserStore
from clippertv.web import auth as web_auth
from clippertv.web.cf_access import HEADER_NAME, AccessVerifier
from clippertv.web.deps import get_queries, get_user_store
from clippertv.web.main import app


@pytest.fixture
def store(monkeypatch):
    conn = libsql.connect(":memory:")
    create_tables(conn)
    seed_category_rules(conn)
    store = UserStore(
        client=conn,
        crypto=CredentialEncryption(CredentialEncryption.generate_key()),
    )
    app.dependency_overrides[get_user_store] = lambda: store
    app.dependency_overrides[get_queries] = lambda: QueryLayer(conn)
    # Stand in for Cloudflare Access: the "token" is just the signed-in email.
    # Signature checks are covered in test_access_auth.py.
    monkeypatch.setattr(web_auth.EnvConfig, "CF_ACCESS_TEAM_DOMAIN", "t.example")
    monkeypatch.setattr(web_auth.EnvConfig, "CF_ACCESS_AUD", "aud")
    monkeypatch.setattr(AccessVerifier, "email_from_token", lambda _self, t: t)
    yield store
    app.dependency_overrides.clear()


def _add_trips(store, account: str, months: list[str]) -> None:
    for i, month in enumerate(months):
        store.client.execute(
            "INSERT INTO trips (account_number, trip_id, start_datetime, operator)"
            " VALUES (?, ?, ?, 'BART')",
            [account, f"{account}-{i}", f"{month}-05T08:00:00"],
        )
    store.client.commit()


def _client(store, user) -> TestClient:
    return TestClient(app, headers={HEADER_NAME: user.email})


def _connected_user(store, email: str):
    """A user who has connected Clipper, so / shows the dashboard."""
    user = store.create_user(email)
    store.set_clipper_credentials(user.id, "clipper@example.com", "pw")
    return user


@pytest.fixture
def people(store):
    alice = store.create_user("alice@example.com")
    bob = store.create_user("bob@example.com")
    carol = store.create_user("carol@example.com")
    for user, acct in [(alice, "111"), (bob, "222"), (carol, "333")]:
        store.discover_and_sync_cards(user.id, [acct])
        _add_trips(store, acct, ["2026-01", "2026-02"])
    return alice, bob, carol


def _labels(client) -> list[str]:
    resp = client.get("/api/comparison")
    assert resp.status_code == 200
    return [d["label"] for d in resp.json()["datasets"]]


def test_unlinked_user_sees_only_own_cards(store, people):
    alice, _, _ = people
    assert _labels(_client(store, alice)) == ["Card 1"]


def test_invite_accept_then_both_see_each_other(store, people):
    alice, bob, carol = people
    alice_client, bob_client = _client(store, alice), _client(store, bob)

    resp = alice_client.post("/settings/sharing/invite", data={"email": bob.email})
    assert resp.status_code == 200
    assert "Invite sent" in resp.text
    assert _labels(bob_client) == ["Card 1"]  # pending shares nothing

    [invite] = store.get_incoming_invites(bob)
    resp = bob_client.post(f"/settings/sharing/{invite.share.id}/accept")
    assert resp.status_code == 200

    assert _labels(alice_client) == ["Alice", "Bob"]
    assert _labels(bob_client) == ["Bob", "Alice"]
    assert _labels(_client(store, carol)) == ["Card 1"]


def test_labels_never_expose_email(store, people):
    alice, bob, _ = people
    store.update_user_name(bob.id, "Alice")  # collides with alice's label
    store.invite_to_compare(alice, bob.email)
    [invite] = store.get_incoming_invites(bob)
    store.accept_invite(bob, invite.share.id)

    labels = _labels(_client(store, alice))
    assert labels == ["Alice", "Alice (2)"]
    assert not any("@" in label for label in labels)


def test_viewer_without_cards_still_sees_linked_friend(store, people):
    alice, bob, _ = people
    store.invite_to_compare(alice, bob.email)
    [invite] = store.get_incoming_invites(bob)
    store.accept_invite(bob, invite.share.id)
    for card in store.get_user_clipper_cards(alice.id):
        store.delete_clipper_card(card.id)

    assert _labels(_client(store, alice)) == ["Bob"]


def test_settings_page_renders_sharing(store, people):
    alice, bob, _ = people
    store.invite_to_compare(bob, alice.email)
    resp = _client(store, alice).get("/settings")
    assert resp.status_code == 200
    assert "Race with friends" in resp.text
    assert "panorama" not in resp.text
    assert "bob@example.com" in resp.text


def test_invalid_email_is_rejected(store, people):
    alice, _, _ = people
    resp = _client(store, alice).post(
        "/settings/sharing/invite", data={"email": "not-an-email"}
    )
    assert "look like an email" in resp.text
    assert store.get_outgoing_invites(alice) == []


def test_dashboard_with_card_before_first_import(store):
    user = _connected_user(store, "new@example.com")
    store.discover_and_sync_cards(user.id, ["444"])
    html = _client(store, user).get("/").text
    assert "No trips yet" in html
    assert "Manage cards" in html
    assert "Monthly activity" not in html


def test_dashboard_compares_recorded_months(store):
    user = _connected_user(store, "rider@example.com")
    store.discover_and_sync_cards(user.id, ["555"])
    client = _client(store, user)
    _add_trips(store, "555", ["2025-11"])
    assert "First recorded month" in client.get("/").text

    store.discover_and_sync_cards(user.id, ["555", "666"])
    _add_trips(store, "666", ["2026-01"])
    html = client.get("/").text
    assert "January 2026" in html
    assert "Same as Nov 2025" in html
    assert "Year to date" not in html


def test_static_files_skip_sign_in(store, monkeypatch):
    """Static assets never resolve a user, so they never touch the database."""

    def fail(_email):
        raise AssertionError("static file looked up a user")

    monkeypatch.setattr(store, "get_or_create_user_by_email", fail)
    resp = TestClient(app, headers={HEADER_NAME: "a@example.com"}).get(
        "/static/style.css"
    )
    assert resp.status_code == 200


def test_signed_out_requests_go_to_login(store):
    client = TestClient(app, follow_redirects=False)
    resp = client.get("/")
    assert resp.status_code == 303
    assert resp.headers["location"] == "/login"
    resp = client.get("/api/trips", headers={"HX-Request": "true"})
    assert resp.status_code == 401
    assert resp.headers["HX-Redirect"] == "/login"
    assert client.get("/login").status_code == 401


def test_page_shows_signed_in_user_and_reauth_banner(store):
    user = _connected_user(store, "banner@example.com")
    store.set_needs_reauth(user.id, True)
    html = _client(store, user).get("/settings").text
    assert "Signed in as banner@example.com" in html
    html = _client(store, user).get("/").text
    assert "Your Clipper password needs updating" in html


def test_signed_out_page_needs_no_database(store):
    """Anonymous requests never build the user store, so /login still renders
    when the database or ENCRYPTION_KEY is unavailable."""

    def broken():
        raise RuntimeError("database unavailable")

    app.dependency_overrides[get_user_store] = broken
    resp = TestClient(app, follow_redirects=False).get("/login")
    assert resp.status_code == 401
