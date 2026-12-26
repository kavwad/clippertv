"""The web app's head start: numbers read before anyone asks for them."""

from datetime import date, datetime

from clippertv.data.queries import QueryLayer
from clippertv.derive.rebuild import rebuild
from clippertv.web import routes
from clippertv.web.deps import get_queries
from clippertv.web.main import app
from clippertv.web.warm import Heartbeat
from tests.web.test_dashboard_load import _client, _ride, env, rider

__all__ = ["env", "rider"]


def test_first_visit_after_a_beat_reads_only_what_changes(env, rider):
    store, _conn, db = env
    store.record_fetch_success(rider.id, datetime(2026, 12, 3, 13))
    ql = QueryLayer(db)
    app.dependency_overrides[get_queries] = lambda: ql
    Heartbeat().beat(ql, store)

    db.count = 0
    assert "Castro" in _client(rider).get("/").text
    assert db.count == 1  # freshness and invites; the rest was ready


def test_friends_standings_are_ready_after_a_beat(env, rider, monkeypatch):
    monkeypatch.setattr(routes, "_today", lambda: date(2026, 12, 4))
    store, conn, db = env
    friend = store.create_user("friend@example.com")
    store.set_clipper_credentials(friend.id, "f@example.com", "pw")
    store.discover_and_sync_cards(friend.id, ["901"])
    conn.execute(
        "INSERT INTO raw_csv (trip_id, account_number, start_datetime, fare, operator)"
        " VALUES ('f1', '901', '2026-11-04T08:00:00', 2.5, 'BART')"
    )
    conn.commit()
    rebuild(db)
    for user in (rider, friend):
        store.record_fetch_success(user.id, datetime(2026, 12, 4, 13))
    store.invite_to_compare(rider, friend.email)
    [invite] = store.get_incoming_invites(friend)
    store.accept_invite(friend, invite.share.id)
    ql = QueryLayer(db)
    app.dependency_overrides[get_queries] = lambda: ql
    Heartbeat().beat(ql, store)

    for user in (rider, friend):
        db.count = 0
        assert "data-open-race" in _client(user).get("/").text
        assert db.count == 1


def test_a_beat_fills_again_only_after_a_rebuild(env, rider, monkeypatch):
    store, conn, db = env
    ql = QueryLayer(db)
    heart = Heartbeat()
    heart.beat(ql, store)

    db.count = 0
    heart.beat(ql, store)
    assert db.count == 1  # just the look at the last rebuild

    # A first import rebuilds over and over: those wait for the gap.
    _ride(conn, "t3", "2026-12-03T08:00:00")
    db.count = 0
    heart.beat(ql, store)
    assert db.count == 1

    monkeypatch.setattr("clippertv.web.warm.FILL_GAP", 0)
    heart.beat(ql, store)
    assert db.count > 2


def test_a_failed_fill_is_not_raised_or_repeated(env, rider, monkeypatch):
    store, _conn, db = env
    ql = QueryLayer(db)
    tries = []

    def broken(*_args):
        tries.append(1)
        raise ValueError("no")

    monkeypatch.setattr("clippertv.web.warm.fill", broken)
    heart = Heartbeat()
    heart.beat(ql, store)
    heart.beat(ql, store)
    assert len(tries) == 1
