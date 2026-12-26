"""Settings offers category chips from the rider's own rides."""

from clippertv.web.deps import get_db
from clippertv.web.main import app
from clippertv.web.settings_routes import category_choices
from tests.web.test_dashboard_load import _client, env, rider

__all__ = ["env", "rider"]


def test_settings_offers_the_riders_own_categories():
    # A rider's own operator gets a chip even without a preset color.
    assert category_choices({"BART", "County Connection", "Other"}, None) == [
        "BART",
        "County Connection",
    ]
    # Chosen earlier but not ridden lately: still offered.
    assert category_choices({"BART"}, ["Caltrain"]) == ["BART", "Caltrain"]
    # No rides yet: the defaults.
    assert "Muni Bus" in category_choices(set(), None)


def test_settings_chips_skip_spend_only_categories(monkeypatch):
    import libsql
    from fastapi.testclient import TestClient

    from clippertv.auth.crypto import CredentialEncryption
    from clippertv.data.db import Database
    from clippertv.data.migrate import migrate
    from clippertv.data.queries import QueryLayer
    from clippertv.data.user_store import UserStore
    from clippertv.web import auth as web_auth
    from clippertv.web.cf_access import HEADER_NAME, AccessVerifier
    from clippertv.web.deps import get_queries, get_user_store

    conn = libsql.connect(":memory:")
    migrate(conn)
    store = UserStore(
        client=conn, crypto=CredentialEncryption(CredentialEncryption.generate_key())
    )
    me = store.create_user("me@example.com")
    store.discover_and_sync_cards(me.id, ["1"])
    conn.execute(
        "INSERT INTO monthly_totals VALUES"
        " ('1', '2026-03', 'County Connection', 4, 4, 10, 0, 0),"
        " ('1', '2026-03', 'MTC', 0, 0, 0, 0, 65)"
    )
    conn.commit()
    app.dependency_overrides[get_user_store] = lambda: store
    app.dependency_overrides[get_queries] = lambda: QueryLayer(conn)
    app.dependency_overrides[get_db] = lambda: Database(lambda: conn)
    monkeypatch.setattr(web_auth.EnvConfig, "CF_ACCESS_TEAM_DOMAIN", "t.example")
    monkeypatch.setattr(web_auth.EnvConfig, "CF_ACCESS_AUD", "aud")
    monkeypatch.setattr(AccessVerifier, "email_from_token", lambda _self, t: t)
    try:
        html = TestClient(app, headers={HEADER_NAME: me.email}).get("/settings").text
    finally:
        app.dependency_overrides.clear()
    assert 'value="County Connection"' in html
    assert 'value="MTC"' not in html


def test_settings_reads_everything_in_one_go(env, rider):
    """Each statement is a round trip to the database: signing in is one more."""
    store, _conn, db = env
    app.dependency_overrides[get_db] = lambda: db
    client = _client(rider)
    client.get("/settings")  # the first visit makes the forwarding address
    friend = store.create_user("friend@example.com")
    store.invite_to_compare(friend, rider.email)

    db.count = 0
    page = client.get("/settings").text
    assert db.count == 1
    assert "friend@example.com" in page
