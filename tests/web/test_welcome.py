"""The first-name question after sign-up, and the race link it makes."""

import libsql
import pytest
from fastapi.testclient import TestClient

from clippertv.auth.crypto import CredentialEncryption
from clippertv.data.db import Database
from clippertv.data.migrate import migrate
from clippertv.data.queries import QueryLayer
from clippertv.data.user_store import UserStore
from clippertv.web import auth as web_auth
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


def _client(email: str) -> TestClient:
    return TestClient(app, headers={HEADER_NAME: email}, follow_redirects=False)


def _user(store, email):
    return store.get_user_by_email(email)


def test_new_rider_is_asked_once_and_gets_a_link(store):
    sam = _client("sjones@example.com")
    # Whichever way they arrive.
    assert sam.get("/login").headers["location"] == "/welcome"
    assert sam.get("/").headers["location"] == "/welcome"
    page = sam.get("/welcome").text
    assert "What's your first name?" in page
    assert "/race/sam</strong>" in page
    assert _user(store, "sjones@example.com").handle is None

    assert sam.post("/welcome", data={"name": " Sam "}).headers["location"] == "/"
    user = _user(store, "sjones@example.com")
    assert (user.name, user.handle) == ("Sam", "sam")
    # Not asked again: on to connecting Clipper, where the link is waiting.
    assert sam.get("/").headers["location"] == "/settings"
    assert sam.get("/login").headers["location"] == "/"
    assert sam.get("/welcome").headers["location"] == "/"
    assert "/race/sam</code>" in sam.get("/settings").text


def test_a_claimed_name_gets_a_number(store):
    for i in range(3):
        _client(f"rider{i}@example.com").post("/welcome", data={"name": "Sam"})
    _client("other@example.com").post("/welcome", data={"name": "Samantha"})
    handles = [_user(store, f"rider{i}@example.com").handle for i in range(3)]
    assert handles == ["sam", "sam2", "sam3"]
    assert _user(store, "other@example.com").handle == "samantha"


@pytest.mark.parametrize(
    ("name", "handle"),
    [
        ("José", "jose"),
        ("Mary Ann", "mary-ann"),
        ("D'Arcy", "darcy"),
        ("  -Al- ", "al"),
        ("小明", "rider"),
        ("x" * 50, "x" * 26),
        ("100%_", "100"),
    ],
)
def test_names_become_links(store, name, handle):
    user = store.create_user("a@example.com")
    assert store.claim_handle(user.id, name) == handle
    assert store.get_user_by_handle(handle).id == user.id


def test_a_name_taken_in_between_is_numbered_again(store, monkeypatch):
    first, second = (store.create_user(f"{n}@example.com") for n in "ab")
    store.set_handle(first.id, "sam")
    real, answers = store.free_handle, ["sam"]
    monkeypatch.setattr(
        store, "free_handle", lambda name: answers.pop() if answers else real(name)
    )
    assert store.claim_handle(second.id, "Sam") == "sam2"


def test_skipping_goes_on_without_a_link(store):
    client = _client("sjones@example.com")
    assert 'href="/settings">Skip for now' in client.get("/welcome").text
    assert 'href="/race/alice">Skip' in client.get("/welcome?race=alice").text
    assert client.get("/settings").status_code == 200
    # A blank name (the browser stops it first) just asks again.
    resp = client.post("/welcome", data={"name": "  ", "race": "alice"})
    assert resp.headers["location"] == "/welcome?race=alice"
    assert _user(store, "sjones@example.com").handle is None


def test_a_link_already_chosen_is_kept(store):
    user = store.create_user("a@example.com")
    store.set_handle(user.id, "bartfan")
    _client(user.email).post("/welcome", data={"name": "Sam"})
    assert store.get_user_by_id(user.id).handle == "bartfan"


def test_settings_suggests_a_link_to_riders_without_one(store):
    store.set_handle(store.create_user("a@example.com").id, "sam")
    user = store.create_user("b@example.com")
    client = _client(user.email)
    assert 'value="sam2"' not in client.get("/settings").text
    store.update_user_name(user.id, "Sam")
    assert 'value="sam2"' in client.get("/settings").text
    assert store.get_user_by_id(user.id).handle is None  # until they save it
