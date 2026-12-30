"""Personal race links: choosing one, asking through it, accepting."""

import libsql
import pytest
from fastapi.testclient import TestClient

from clippertv.auth.crypto import CredentialEncryption
from clippertv.data.db import Database
from clippertv.data.migrate import migrate
from clippertv.data.queries import QueryLayer
from clippertv.data.user_store import HandleError, UserStore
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
    """Her email's name differs from her handle, to catch it leaking."""
    user = store.create_user("asmith77@example.com")
    store.set_handle(user.id, "alice")
    return store.get_user_by_id(user.id)


def _client(email: str | None = None) -> TestClient:
    headers = {HEADER_NAME: email} if email else {}
    return TestClient(app, headers=headers, follow_redirects=False)


def _friends(store, user) -> list[str]:
    return [view.other_label for view in store.get_links(user)]


def test_new_rider_signs_up_asks_and_is_accepted(store, alice):
    # Signed out: whose link it is, a preview for chat apps, and a way in.
    page = _client().get("/race/Alice")
    assert page.status_code == 200
    assert 'og:title" content="Alice wants to race"' in page.text
    assert "/static/og-race.jpg?v=" in page.text
    assert "asmith77" not in page.text
    assert '/login?race=alice">Sign up for ClipperTV</a>' in page.text
    assert '/login?race=alice">Sign in</a>' in page.text

    # Back from Cloudflare's sign-in, with no account until now.
    bob_client = _client("bob@example.com")
    back = bob_client.get("/login?race=alice")
    assert back.headers["location"] == "/race/alice"
    page = bob_client.get("/race/alice")
    assert 'placeholder="Your first name"' in page.text
    assert "Race Alice</button>" in page.text
    bob = store.get_user_by_email("bob@example.com")
    assert store.get_outgoing_invites(bob) == []  # opening it asks nothing

    asked = bob_client.post("/race/alice", data={"name": "Bobby"})
    assert asked.headers["location"] == "/race/alice"
    assert store.get_user_by_email("bob@example.com").handle == "bobby"
    page = bob_client.get("/race/alice")
    assert "Waiting for Alice to accept" in page.text
    assert "Connect Clipper</a>" in page.text
    assert _friends(store, alice) == []  # nothing shared until she accepts

    # Bob never learns her email, before or after.
    assert "asmith77@" not in bob_client.get("/settings").text
    [ask] = store.get_incoming_invites(alice)
    assert ask.other_email == bob.email
    _client(alice.email).post(f"/settings/sharing/{ask.share.id}/accept")
    assert _friends(store, alice) == ["Bobby"]
    assert "racing Alice" in bob_client.get("/race/alice").text


def test_asking_by_link_never_shows_the_owners_email_name(store, alice):
    """Without a display name, she stays "Alice", even with her link turned off."""
    bob = store.create_user("bob@example.com")
    store.discover_and_sync_cards(alice.id, ["111"])
    store.client.execute(
        "INSERT INTO monthly_totals VALUES ('111', '2026-03', 'BART', 1, 1, 3, 0, 0)"
    )
    store.client.commit()
    client = _client(bob.email)
    client.post("/race/alice")
    assert [v.other_label for v in store.get_outgoing_invites(bob)] == ["Alice"]
    store.accept_invite(alice, store.get_incoming_invites(alice)[0].share.id)
    for _ in range(2):
        assert _friends(store, bob) == ["Alice"]
        assert "asmith77" not in client.get("/settings").text
        [line] = client.get("/api/comparison").json()["datasets"]
        assert line["label"] == "Alice"
        store.set_handle(alice.id, "")
    # Nor the last name: the link shows only the first.
    store.update_user_name(alice.id, "Ali Smith")
    assert _friends(store, bob) == ["Ali"]


def test_dashboard_says_someone_wants_to_race(store, alice):
    store.discover_and_sync_cards(alice.id, ["111"])
    client = _client(alice.email)
    assert "to race you" not in client.get("/").text
    _client("bob@example.com").post("/race/alice")
    assert client.get("/").text.count("wants to race you!") == 1
    _client("carol@example.com").post("/race/alice")
    page = client.get("/").text
    assert page.count("wants to race you!") == 2
    # Who is asking: a name alone could be anyone's.
    assert "bob@example.com" in page and "carol@example.com" in page


def test_a_taken_name_is_refused(store, alice):
    bob = _client("bob@example.com")
    html = bob.post("/settings/sharing/link", data={"handle": " ALICE "}).text
    assert "alice is taken" in html
    html = bob.post("/settings/sharing/link", data={"handle": "Bob-2"}).text
    assert "/race/bob-2" in html
    assert store.get_user_by_handle("alice").id == alice.id
    # Saving your own name again is fine.
    store.set_handle(alice.id, "alice")


def test_losing_a_race_for_a_name_says_it_is_taken(store, alice, monkeypatch):
    bob = store.create_user("bob@example.com")
    real, calls = store.get_user_by_handle, []

    def late(handle):
        calls.append(handle)
        return None if len(calls) == 1 else real(handle)

    monkeypatch.setattr(store, "get_user_by_handle", late)
    with pytest.raises(HandleError, match="taken"):
        store.set_handle(bob.id, "alice")
    assert store.get_user_by_id(bob.id).handle == "rider"


@pytest.mark.parametrize("bad", ["a b", "-a", "a-", "a/b", "é", "x" * 31, "<b>"])
def test_names_that_do_not_fit_a_link(store, alice, bad):
    html = (
        _client(alice.email).post("/settings/sharing/link", data={"handle": bad}).text
    )
    assert "letters, numbers and hyphens" in html
    assert store.get_user_by_id(alice.id).handle == "alice"


def test_a_link_can_be_turned_off(store, alice):
    client = _client(alice.email)
    # Clearing the name by mistake doesn't do it.
    html = client.post("/settings/sharing/link", data={"handle": " "}).text
    assert "Enter a name" in html
    assert store.get_user_by_id(alice.id).handle == "alice"
    assert "Your link is off" in client.post("/settings/sharing/link/off").text
    page = _client().get("/race/alice")
    assert page.status_code == 404
    assert "/static/og-card.jpg?v=" in page.text
    _client("bob@example.com").post("/race/alice")
    assert store.get_incoming_invites(alice) == []
    # Two riders without a link don't collide.
    store.set_handle(store.create_user("bob2@example.com").id, "")

    store.update_user_name(alice.id, "Alice")
    for _ in range(2):  # pressed twice, it stays the same link
        html = client.post("/settings/sharing/link/on").text
        code = store.get_user_by_id(alice.id).race_code
        assert f'/race/alice/{code}"' in html


def test_your_own_link(store, alice):
    client = _client(alice.email)
    assert "This is your link" in client.get("/race/alice").text
    client.post("/race/alice")
    assert store.get_outgoing_invites(alice) == []


def test_asking_someone_who_already_invited_you_links_you(store, alice):
    bob = store.create_user("bob@example.com")
    store.invite_to_compare(alice, bob.email)
    _client(bob.email).post("/race/alice")
    assert _friends(store, alice) == ["Bob"]


def test_asking_signed_out_goes_to_sign_in(store, alice):
    resp = _client().post("/race/alice")
    assert resp.headers["location"].endswith("/login?race=alice")
    assert store.get_incoming_invites(alice) == []


def test_sign_in_only_returns_to_this_site(store, alice):
    client = _client(alice.email)
    for evil in ("//evil.example/../x", "../settings", "a/../../x", "a/b/c"):
        resp = client.get("/login", params={"race": evil})
        assert resp.headers["location"] == "/"


def test_request_log_leaves_the_handle_out(store, alice, monkeypatch):
    seen = []
    real = request_log.logs.event
    monkeypatch.setattr(
        request_log.logs,
        "event",
        lambda name, **fields: seen.append(fields) or real(name, **fields),
    )
    _client().get("/race/alice")
    _client().get("/race/alice/c0de")
    assert [f["path"] for f in seen] == ["/race/<handle>"] * 2
