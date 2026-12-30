"""The web app caps how often it signs in to Clipper."""

from unittest.mock import patch

import libsql
import pytest
from fastapi.testclient import TestClient

from clippertv.auth.crypto import CredentialEncryption
from clippertv.data.migrate import migrate
from clippertv.data.user_store import UserStore
from clippertv.web import auth as web_auth
from clippertv.web.cf_access import HEADER_NAME, AccessVerifier
from clippertv.web.clipper_limit import LoginLimiter, get_login_limiter
from clippertv.web.deps import get_user_store
from clippertv.web.main import app


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def test_per_user_limit_then_window_frees_it():
    clock = Clock()
    limiter = LoginLimiter(per_user=2, overall=10, window=60, clock=clock)
    assert limiter.allow("a") and limiter.allow("a")
    assert not limiter.allow("a")
    assert limiter.allow("b")  # someone else isn't held up
    clock.now = 60
    assert limiter.allow("a")


def test_overall_limit_holds_across_users():
    limiter = LoginLimiter(per_user=5, overall=3, window=60, clock=Clock())
    assert all(limiter.allow(u) for u in ("a", "b", "c"))
    assert not limiter.allow("d")


def test_refused_attempts_do_not_count():
    clock = Clock()
    limiter = LoginLimiter(per_user=1, overall=10, window=60, clock=clock)
    assert limiter.allow("a")
    for _ in range(5):
        assert not limiter.allow("a")
    clock.now = 60
    assert limiter.allow("a")


@pytest.fixture
def client(monkeypatch):
    conn = libsql.connect(":memory:")
    migrate(conn)
    store = UserStore(
        client=conn, crypto=CredentialEncryption(CredentialEncryption.generate_key())
    )
    limiter = LoginLimiter(per_user=2, overall=10, window=3600, clock=Clock())
    app.dependency_overrides[get_user_store] = lambda: store
    app.dependency_overrides[get_login_limiter] = lambda: limiter
    monkeypatch.setattr(web_auth.EnvConfig, "CF_ACCESS_TEAM_DOMAIN", "t.example")
    monkeypatch.setattr(web_auth.EnvConfig, "CF_ACCESS_AUD", "aud")
    monkeypatch.setattr(AccessVerifier, "email_from_token", lambda _self, t: t)
    user = store.create_user("a@example.com")
    store.set_clipper_credentials(user.id, "clipper@example.com", "pw")
    yield TestClient(
        app, headers={HEADER_NAME: user.email, "Sec-Fetch-Site": "same-origin"}
    )
    app.dependency_overrides.clear()


@patch("clippertv.web.settings_routes.validate_and_discover", return_value=None)
def test_connect_stops_calling_clipper_after_the_limit(validate, client):
    form = {"clipper_email": "x@example.com", "clipper_password": "guess"}
    for _ in range(2):
        resp = client.post("/settings/clipper", data=form)
        assert "accept that email" in resp.text
    resp = client.post("/settings/clipper", data=form)
    assert "try again in an hour" in resp.text
    assert validate.call_count == 2


@patch("clippertv.web.settings_routes.validate_and_discover", return_value=[])
def test_refresh_shares_the_limit(validate, client):
    client.post("/settings/refresh-cards")
    client.post(
        "/settings/clipper",
        data={"clipper_email": "x@example.com", "clipper_password": "pw"},
    )
    resp = client.post("/settings/refresh-cards")
    assert resp.status_code == 200
    assert "try again in an hour" in resp.text
    assert validate.call_count == 2
