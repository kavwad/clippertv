"""Tests for Cloudflare Access sign-in."""

import asyncio
import time
from types import SimpleNamespace

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from clippertv.web import auth as auth_module
from clippertv.web.auth import AccessAuthBackend
from clippertv.web.cf_access import AccessVerifier

TEAM = "example.cloudflareaccess.com"
AUD = "test-aud-tag"


@pytest.fixture
def signing_key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture
def verifier(signing_key, monkeypatch):
    v = AccessVerifier(TEAM, AUD)
    # Serve our test public key instead of fetching Cloudflare's certs.
    fake_key = SimpleNamespace(key=signing_key.public_key())
    monkeypatch.setattr(v._jwks, "get_signing_key_from_jwt", lambda _t: fake_key)
    return v


def _token(key, **overrides) -> str:
    claims = {
        "email": "Rider@Example.com",
        "aud": [AUD],
        "iss": f"https://{TEAM}",
        "exp": int(time.time()) + 300,
        "iat": int(time.time()),
    }
    claims.update(overrides)
    return jwt.encode(claims, key, algorithm="RS256")


class TestAccessVerifier:
    def test_valid_token_returns_lowercased_email(self, verifier, signing_key):
        assert verifier.email_from_token(_token(signing_key)) == "rider@example.com"

    def test_wrong_audience_rejected(self, verifier, signing_key):
        token = _token(signing_key, aud=["another-app"])
        assert verifier.email_from_token(token) is None

    def test_wrong_issuer_rejected(self, verifier, signing_key):
        token = _token(signing_key, iss="https://evil.cloudflareaccess.com")
        assert verifier.email_from_token(token) is None

    def test_expired_token_rejected(self, verifier, signing_key):
        token = _token(signing_key, exp=int(time.time()) - 60)
        assert verifier.email_from_token(token) is None

    def test_token_signed_by_other_key_rejected(self, verifier):
        other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        assert verifier.email_from_token(_token(other)) is None

    def test_garbage_token_rejected(self, verifier):
        assert verifier.email_from_token("not-a-jwt") is None

    def test_team_domain_accepts_url_form(self):
        v = AccessVerifier(f"https://{TEAM}/", AUD)
        assert v.issuer == f"https://{TEAM}"


class _FakeStore:
    def __init__(self):
        self.emails: list[str] = []

    def get_or_create_user_by_email(self, email):
        self.emails.append(email)
        return SimpleNamespace(id="u1", email=email, name=None, needs_reauth=False)


@pytest.fixture
def store(monkeypatch):
    s = _FakeStore()
    monkeypatch.setattr(auth_module, "get_user_store", lambda: s)
    return s


def _conn(headers=None, cookies=None):
    return SimpleNamespace(headers=headers or {}, cookies=cookies or {})


def _auth(backend, conn):
    return asyncio.run(backend.authenticate(conn))  # ty: ignore[invalid-argument-type]


class TestAccessAuthBackend:
    def test_header_token_signs_user_in(self, verifier, signing_key, store):
        backend = AccessAuthBackend(verifier)
        conn = _conn(headers={"cf-access-jwt-assertion": _token(signing_key)})
        result = _auth(backend, conn)
        assert result is not None
        assert result[1].identity == "u1"
        assert store.emails == ["rider@example.com"]

    def test_cookie_token_signs_user_in(self, verifier, signing_key, store):
        backend = AccessAuthBackend(verifier)
        conn = _conn(cookies={"CF_Authorization": _token(signing_key)})
        assert _auth(backend, conn) is not None

    def test_no_token_is_anonymous(self, verifier, store):
        assert _auth(AccessAuthBackend(verifier), _conn()) is None
        assert store.emails == []

    def test_bad_token_is_anonymous(self, verifier, store):
        conn = _conn(headers={"cf-access-jwt-assertion": "forged"})
        assert _auth(AccessAuthBackend(verifier), conn) is None
        assert store.emails == []

    def test_unconfigured_without_dev_email_fails_closed(self, store, monkeypatch):
        cfg = auth_module.EnvConfig
        monkeypatch.setattr(cfg, "CF_ACCESS_TEAM_DOMAIN", None)
        monkeypatch.setattr(cfg, "CF_ACCESS_AUD", None)
        monkeypatch.setattr(cfg, "DEV_AUTH_EMAIL", None)
        assert _auth(AccessAuthBackend(), _conn()) is None

    def test_dev_email_used_only_when_access_unconfigured(self, store, monkeypatch):
        cfg = auth_module.EnvConfig
        monkeypatch.setattr(cfg, "CF_ACCESS_TEAM_DOMAIN", None)
        monkeypatch.setattr(cfg, "CF_ACCESS_AUD", None)
        monkeypatch.setattr(cfg, "DEV_AUTH_EMAIL", "Dev@Example.com")
        assert _auth(AccessAuthBackend(), _conn()) is not None
        assert store.emails == ["dev@example.com"]

    def test_dev_email_ignored_when_access_configured(
        self, verifier, store, monkeypatch
    ):
        monkeypatch.setattr(auth_module.EnvConfig, "DEV_AUTH_EMAIL", "dev@x.com")
        assert _auth(AccessAuthBackend(verifier), _conn()) is None

    @pytest.mark.parametrize(
        "team, aud", [("example.cloudflareaccess.com", None), (None, "aud")]
    )
    def test_half_configured_access_fails_closed(self, store, monkeypatch, team, aud):
        cfg = auth_module.EnvConfig
        monkeypatch.setattr(cfg, "CF_ACCESS_TEAM_DOMAIN", team)
        monkeypatch.setattr(cfg, "CF_ACCESS_AUD", aud)
        monkeypatch.setattr(cfg, "DEV_AUTH_EMAIL", "dev@example.com")
        assert _auth(AccessAuthBackend(), _conn()) is None
        assert store.emails == []
