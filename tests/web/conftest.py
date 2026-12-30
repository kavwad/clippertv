"""Fixtures several web test modules use."""

import libsql
import pytest

from clippertv.auth.crypto import CredentialEncryption
from clippertv.data.db import Database
from clippertv.data.migrate import migrate
from clippertv.data.queries import QueryLayer
from clippertv.data.user_store import UserStore
from clippertv.web import auth as web_auth
from clippertv.web.cf_access import AccessVerifier
from clippertv.web.deps import get_db, get_queries, get_user_store
from clippertv.web.main import app
from tests.web.support import CountingDatabase, add_ride


@pytest.fixture
def access(monkeypatch):
    """Cloudflare Access faked: the token in the header is the rider's email."""
    monkeypatch.setattr(web_auth.EnvConfig, "CF_ACCESS_TEAM_DOMAIN", "t.example")
    monkeypatch.setattr(web_auth.EnvConfig, "CF_ACCESS_AUD", "aud")
    monkeypatch.setattr(AccessVerifier, "email_from_token", lambda _self, t: t)


@pytest.fixture
def env(access):
    """The app on a fresh database: its store, connection and counting Database."""
    conn = libsql.connect(":memory:")
    migrate(conn)
    store = UserStore(
        client=conn, crypto=CredentialEncryption(CredentialEncryption.generate_key())
    )
    db = CountingDatabase(conn)
    app.dependency_overrides[get_user_store] = lambda: store
    app.dependency_overrides[get_queries] = lambda: QueryLayer(db)
    yield store, conn, db
    app.dependency_overrides.clear()


@pytest.fixture
def rider(env):
    """Someone with card 900 and two Muni rides, in November and December 2026."""
    store, conn, _db = env
    user = store.create_user("a@example.com")
    store.set_clipper_credentials(user.id, "c@example.com", "pw")
    store.discover_and_sync_cards(user.id, ["900"])
    add_ride(conn, "t1", "2026-11-03T08:00:00")
    add_ride(conn, "t2", "2026-12-02T08:00:00")
    return user


@pytest.fixture
def bank_env(access):
    """As ``env``, with the database uploads write to: its store and Database."""
    conn = libsql.connect(":memory:")
    migrate(conn)
    store = UserStore(
        client=conn, crypto=CredentialEncryption(CredentialEncryption.generate_key())
    )
    db = Database(lambda: conn)
    app.dependency_overrides[get_user_store] = lambda: store
    app.dependency_overrides[get_queries] = lambda: QueryLayer(conn)
    app.dependency_overrides[get_db] = lambda: db
    yield store, db
    app.dependency_overrides.clear()


@pytest.fixture
def store(access):
    """The app on a fresh database, as its UserStore. Several modules have their own."""
    conn = libsql.connect(":memory:")
    migrate(conn)
    db = Database(lambda: conn)
    store = UserStore(
        client=db, crypto=CredentialEncryption(CredentialEncryption.generate_key())
    )
    app.dependency_overrides[get_user_store] = lambda: store
    app.dependency_overrides[get_queries] = lambda: QueryLayer(db)
    app.dependency_overrides[get_db] = lambda: db
    yield store
    app.dependency_overrides.clear()
