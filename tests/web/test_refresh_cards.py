"""Refreshing cards in Settings follows the import's reconnect rule."""

from unittest.mock import patch

import libsql
import pytest
from fastapi.testclient import TestClient

from clippertv.auth.crypto import CredentialEncryption
from clippertv.data.migrate import migrate
from clippertv.data.user_store import UserStore
from clippertv.scheduler.service import REAUTH_AFTER_FAILURES
from clippertv.web import auth as web_auth
from clippertv.web.cf_access import HEADER_NAME, AccessVerifier
from clippertv.web.deps import get_user_store
from clippertv.web.main import app


@pytest.fixture
def store(monkeypatch):
    conn = libsql.connect(":memory:")
    migrate(conn)
    store = UserStore(
        client=conn, crypto=CredentialEncryption(CredentialEncryption.generate_key())
    )
    app.dependency_overrides[get_user_store] = lambda: store
    monkeypatch.setattr(web_auth.EnvConfig, "CF_ACCESS_TEAM_DOMAIN", "t.example")
    monkeypatch.setattr(web_auth.EnvConfig, "CF_ACCESS_AUD", "aud")
    monkeypatch.setattr(AccessVerifier, "email_from_token", lambda _self, t: t)
    yield store
    app.dependency_overrides.clear()


@patch("clippertv.web.settings_routes.validate_and_discover", return_value=None)
def test_one_refused_refresh_does_not_ask_for_a_reconnect(_validate, store):
    user = store.create_user("a@example.com")
    store.set_clipper_credentials(user.id, "clipper@example.com", "pw")
    client = TestClient(
        app,
        headers={HEADER_NAME: user.email, "Sec-Fetch-Site": "same-origin"},
    )

    for attempt in range(1, REAUTH_AFTER_FAILURES + 1):
        resp = client.post("/settings/refresh-cards")
        # A banner the page can show, not an error htmx would drop.
        assert resp.status_code == 200
        assert "turned the sign-in away" in resp.text
        flagged = store.get_user_by_id(user.id).needs_reauth
        assert flagged is (attempt == REAUTH_AFTER_FAILURES)
