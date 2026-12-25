"""The first name asked at sign-up, and the race link everyone gets."""

import importlib

import libsql
import pytest
from fastapi.testclient import TestClient

from clippertv.auth.crypto import CredentialEncryption
from clippertv.data.db import Database
from clippertv.data.migrate import migrate
from clippertv.data.queries import QueryLayer
from clippertv.data.user_store import UserStore
from clippertv.web import auth as web_auth
from clippertv.web import settings_routes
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


def test_the_name_is_asked_with_the_clipper_sign_in(store, monkeypatch):
    # Clipper refuses the password: the name is kept, and not asked again.
    monkeypatch.setattr(settings_routes, "validate_and_discover", lambda *_: None)
    sam = _client("sjones@example.com")
    page = sam.get("/settings").text
    assert page.count(">First name<") == 2  # the Connect form and Account
    assert 'value="rider"' in page
    form = {"clipper_email": "s@x.com", "clipper_password": "p", "name": " Sam "}
    assert "accept that email" in sam.post("/settings/clipper", data=form).text
    user = store.get_user_by_email("sjones@example.com")
    assert (user.name, user.handle) == ("Sam", "sam")
    page = sam.get("/settings").text
    assert page.count(">First name<") == 1
    assert 'data-copy="' in page
    assert '/race/sam"' in page


def test_the_clipper_email_can_differ_from_the_sign_in_email(store):
    sam = _client("sam@example.com")
    page = sam.get("/settings").text
    assert ">clippercard.com login email<" in page
    assert 'value="sam@example.com"' not in page  # not guessed from the sign-in
    assert 'href="https://www.clippercard.com/forgot-password"' in page
    user = store.get_user_by_email("sam@example.com")
    store.set_clipper_credentials(user.id, "clipper@example.com", "p")
    page = sam.get("/settings").text
    assert 'value="clipper@example.com"' in page
    assert 'href="https://www.clippercard.com/forgot-password"' in page


def test_saving_a_name_updates_the_link_without_a_reload(store):
    client = _client("sam@example.com")
    client.get("/settings")
    first = client.post("/settings/name", data={"name": "Sam"})
    assert "HX-Refresh" not in first.headers
    assert 'id="sharing" hx-swap-oob="true"' in first.text
    assert '/race/sam"' in first.text
    assert 'id="connect-name" hx-swap-oob="delete"' in first.text
    # The link is already sam: leave it (and any edit under way) alone.
    again = client.post("/settings/name", data={"name": "Samantha"})
    assert again.status_code == 200 and again.text.strip() == ""


def test_a_claimed_name_gets_a_number(store):
    users = [store.create_user(f"r{i}@example.com") for i in range(4)]
    assert [u.handle for u in users] == ["rider", "rider2", "rider3", "rider4"]
    for user, name in zip(users, ["Sam", "Sam Lee", "SAM", "Samantha"], strict=True):
        assert store.set_first_name(user, name)
    handles = [store.get_user_by_id(u.id).handle for u in users]
    assert handles == ["sam", "sam2", "sam3", "samantha"]


@pytest.mark.parametrize(
    ("name", "handle"),
    [
        ("José", "jose"),
        ("Mary-Ann Lee", "mary-ann"),
        ("D'Arcy", "darcy"),
        ("  -Al- ", "al"),
        ("小明", "rider"),
        ("x" * 50, "x" * 26),
        ("100%_", "100"),
    ],
)
def test_names_become_links(store, name, handle):
    user = store.create_user("a@example.com")
    store.set_handle(user.id, "")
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


def test_a_link_chosen_or_turned_off_is_left_alone(store):
    user = store.create_user("a@example.com")
    client = _client(user.email)
    for handle in ("bartfan", ""):
        store.set_handle(user.id, handle)
        resp = client.post("/settings/name", data={"name": "Sam"})
        assert "hx-refresh" not in resp.headers
        assert store.get_user_by_id(user.id).handle == (handle or None)
    assert "Your link is off" in client.get("/settings").text


def test_naming_yourself_in_settings_renames_the_link(store):
    user = store.create_user("a@example.com")
    resp = _client(user.email).post("/settings/name", data={"name": "Sam"})
    assert '/race/sam"' in resp.text
    assert store.get_user_by_id(user.id).handle == "sam"


def test_migration_gives_existing_riders_a_link(store):
    ids = [store.create_user(f"{n}@example.com").id for n in "abcd"]
    names = ["Sam Lee", None, "Sam", "Zoe"]
    for user_id, name in zip(ids, names, strict=True):
        store.update_user_name(user_id, name)
        store.set_handle(user_id, "")
    store.set_handle(ids[3], "sam")
    name = "clippertv.data.migrations.0018_race_link_for_everyone"
    importlib.import_module(name).up(store.client)
    handles = [store.get_user_by_id(user_id).handle for user_id in ids]
    assert handles == ["sam2", "rider", "sam3", "sam"]
