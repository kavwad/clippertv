"""One-person friend invite links, from Settings to Accept."""

import re

import libsql
import pytest
from fastapi.testclient import TestClient

from clippertv.auth.crypto import CredentialEncryption
from clippertv.data.db import Database
from clippertv.data.migrate import migrate
from clippertv.data.queries import QueryLayer
from clippertv.data.user_store import UserStore
from clippertv.web import auth as web_auth
from clippertv.web import request_log
from clippertv.web.cf_access import HEADER_NAME, AccessVerifier
from clippertv.web.deps import get_db, get_queries, get_user_store
from clippertv.web.main import app


@pytest.fixture
def store(monkeypatch):
    conn = libsql.connect(":memory:")
    migrate(conn)
    db = Database(lambda: conn)
    store = UserStore(
        client=db, crypto=CredentialEncryption(CredentialEncryption.generate_key())
    )
    app.dependency_overrides[get_user_store] = lambda: store
    app.dependency_overrides[get_queries] = lambda: QueryLayer(db)
    app.dependency_overrides[get_db] = lambda: db
    monkeypatch.setattr(web_auth.EnvConfig, "CF_ACCESS_TEAM_DOMAIN", "t.example")
    monkeypatch.setattr(web_auth.EnvConfig, "CF_ACCESS_AUD", "aud")
    monkeypatch.setattr(AccessVerifier, "email_from_token", lambda _self, t: t)
    yield store
    app.dependency_overrides.clear()


@pytest.fixture
def alice(store):
    return store.create_user("alice@example.com")


def _client(email: str | None = None) -> TestClient:
    headers = {HEADER_NAME: email} if email else {}
    return TestClient(app, headers=headers, follow_redirects=False)


def _friends(store, user) -> list[str]:
    return [view.other_email for view in store.get_links(user)]


def test_new_rider_signs_in_and_lands_back_on_the_invite(store, alice):
    html = _client(alice.email).post("/settings/sharing/links").text
    [token] = set(re.findall(r"/invite/([0-9a-f]+)", html))

    # Signed out: who it's from, a preview for chat apps, and a way in.
    page = _client().get(f"/invite/{token}")
    assert page.status_code == 200
    assert 'og:title" content="Alice wants to compare rides"' in page.text
    assert alice.email not in page.text
    assert f"/login?invite={token}" in page.text
    assert "Accept</button>" not in page.text

    # Back from Cloudflare's sign-in, with no account until now.
    bob = _client("bob@example.com")
    back = bob.get(f"/login?invite={token}")
    assert back.headers["location"] == f"/invite/{token}"
    page = bob.get(f"/invite/{token}")
    assert "Accept</button>" in page.text
    assert "see you as Bob" in page.text
    assert _friends(store, alice) == []  # opening it links nobody

    done = bob.post(f"/invite/{token}/accept")
    assert done.status_code == 303
    page = bob.get(done.headers["location"])
    assert "You and Alice can now compare rides" in page.text
    assert "connect your Clipper account" in page.text
    assert _friends(store, alice) == ["bob@example.com"]
    assert store.get_invite_links(alice) == []


def test_a_link_works_once(store, alice):
    token = store.create_invite_link(alice).token
    _client("bob@example.com").post(f"/invite/{token}/accept")
    carol = _client("carol@example.com")
    assert carol.get(f"/invite/{token}").status_code == 404
    carol.post(f"/invite/{token}/accept")
    assert _friends(store, alice) == ["bob@example.com"]
    page = _client().get(f"/invite/{token}")
    assert page.status_code == 404
    assert "Alice" not in page.text


def test_expired_and_cancelled_links_are_gone(store, alice):
    bob = store.create_user("bob@example.com")
    old = store.create_invite_link(alice)
    store.client.execute("UPDATE invite_links SET expires_at = '2020-01-01 00:00:00'")
    store.client.commit()
    cancelled = store.create_invite_link(alice)
    # Only its sender can cancel it.
    _client(bob.email).post(f"/settings/sharing/links/{cancelled.id}/cancel")
    assert store.get_invite_links(alice) == [cancelled]
    _client(alice.email).post(f"/settings/sharing/links/{cancelled.id}/cancel")
    for token in (old.token, cancelled.token, "nonsense"):
        assert _client(bob.email).get(f"/invite/{token}").status_code == 404
        assert not store.accept_invite_link(bob, token)
    assert _friends(store, alice) == []


def test_opening_your_own_link_does_not_use_it(store, alice):
    token = store.create_invite_link(alice).token
    client = _client(alice.email)
    assert "This is your invite link" in client.get(f"/invite/{token}").text
    client.post(f"/invite/{token}/accept")
    assert len(store.get_invite_links(alice)) == 1


def test_already_linked_leaves_the_link_for_someone_else(store, alice):
    bob = store.create_user("bob@example.com")
    first, second = (store.create_invite_link(alice).token for _ in range(2))
    assert store.accept_invite_link(bob, first)
    assert not store.accept_invite_link(bob, second)
    assert store.open_invite_link(second, bob).state == "linked"
    assert _friends(store, alice) == [bob.email]
    assert store.open_invite_link(second, None).state == "open"


@pytest.mark.parametrize("alice_asked", [True, False])
def test_accepting_replaces_a_waiting_email_invite(store, alice, alice_asked):
    bob = store.create_user("bob@example.com")
    sender, target = (alice, bob) if alice_asked else (bob, alice)
    store.invite_to_compare(sender, target.email)
    assert store.accept_invite_link(bob, store.create_invite_link(alice).token)
    for user, friend in ((alice, bob), (bob, alice)):
        assert _friends(store, user) == [friend.email]
        assert store.get_incoming_invites(user) == []
        assert store.get_outgoing_invites(user) == []


def test_unlinking_does_not_revive_a_used_link(store, alice):
    bob = store.create_user("bob@example.com")
    token = store.create_invite_link(alice).token
    store.accept_invite_link(bob, token)
    store.remove_share(alice, store.get_links(alice)[0].share.id)
    assert store.open_invite_link(token, bob).state == "gone"


def test_deleting_the_account_ends_its_links(store, alice):
    token = store.create_invite_link(alice).token
    store.delete_user(alice)
    assert store.open_invite_link(token, None).state == "gone"


def test_accept_signed_out_goes_to_sign_in(store, alice):
    token = store.create_invite_link(alice).token
    resp = _client().post(f"/invite/{token}/accept")
    assert resp.headers["location"].endswith(f"/login?invite={token}")
    assert len(store.get_invite_links(alice)) == 1


def test_login_only_returns_to_invites_on_this_site(store):
    resp = _client("bob@example.com").get(
        "/login", params={"invite": "//evil.example/../x"}
    )
    assert resp.headers["location"] == "/invite/%2F%2Fevil.example%2F..%2Fx"


def test_request_log_leaves_the_token_out(store, alice, monkeypatch):
    seen = []
    real = request_log.logs.event
    monkeypatch.setattr(
        request_log.logs,
        "event",
        lambda name, **fields: seen.append(fields) or real(name, **fields),
    )
    token = store.create_invite_link(alice).token
    _client().get(f"/invite/{token}")
    _client().post(f"/invite/{token}/accept")
    assert [f["path"] for f in seen] == ["/invite/<token>", "/invite/<token>/accept"]
    assert token not in str(seen)
