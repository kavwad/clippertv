"""Share images over HTTP: signed in only, and only the rider's own rides."""

import re

from clippertv.data.db import Database
from clippertv.derive.rebuild import rebuild
from tests.web.test_dashboard_load import _client, env, rider  # noqa: F401


def test_dialog_and_image(env, rider):  # noqa: F811
    client = _client(rider)
    page = client.get("/partials/share").text
    assert 'value="rides:2026-12"' in page
    assert "Add your name" in page  # none chosen: the email isn't used
    reply = client.get("/share.png", params={"key": "rides:2026"})
    assert reply.status_code == 200
    assert reply.headers["content-type"] == "image/png"
    assert "no-store" in reply.headers["cache-control"]
    assert reply.content.startswith(b"\x89PNG")


def test_every_share_icon_opens_an_image_on_offer(env, rider):  # noqa: F811
    _store, conn, _db = env
    conn.execute(
        "INSERT INTO raw_csv (trip_id, account_number, start_datetime,"
        " start_location, fare, operator, last_seen) VALUES"
        " ('t9', '900', '2026-12-04T08:00:00', '6', 2.75, 'AC Transit',"
        " '2026-12-19 10:00:00')"
    )
    conn.commit()
    rebuild(Database(lambda: conn))
    client = _client(rider)
    page = client.get("/").text
    keys = set(re.findall(r'data-share-image="([^"]+)"', page))
    assert {"rides:2026-12", "rides:2026", "rides:all", "systems", "line"} <= keys
    assert not any(k.startswith("streak") for k in keys)  # two days isn't one
    # "data-share" is the race link button's: base.html would share it as a URL.
    assert not re.search(r'data-share="(rides|line|systems|streak)', page)
    for key in keys - {"line"}:  # "line" opens at the most ridden one
        assert client.get("/share.png", params={"key": key}).status_code == 200


def test_unknown_image_is_404(env, rider):  # noqa: F811
    assert (
        _client(rider).get("/share.png", params={"key": "rides:1999"}).status_code
        == 404
    )


def test_another_rider_gets_nothing_of_theirs(env, rider):  # noqa: F811
    store, _conn, _db = env
    other = _client(store.create_user("b@example.com"))
    assert "No rides to share yet" in other.get("/partials/share").text
    assert other.get("/share.png", params={"key": "rides:2026"}).status_code == 404


def test_hand_entered_dates_do_not_make_a_streak(env, rider):  # noqa: F811
    from clippertv.data.queries import QueryLayer

    _store, conn, db = env
    before = QueryLayer(db).ride_days(["900"])
    assert before
    conn.execute(
        "INSERT INTO boardings (account_number, ts, operator, mode, fare, source,"
        " source_ref, journey) VALUES"
        " ('900', '2026-12-05T00:00:00', 'Muni', 'Muni Bus', 0, 'manual', 'm:1', 99)"
    )
    assert QueryLayer(db).ride_days(["900"]) == before


def test_a_streak_shows_at_the_top_and_opens_its_image(env, rider):  # noqa: F811
    _store, conn, _db = env
    conn.executemany(
        "INSERT INTO raw_csv (trip_id, account_number, start_datetime,"
        " start_location, fare, operator, last_seen) VALUES"
        " (?, '900', ?, '6', 2.75, 'AC Transit', '2026-12-19 10:00:00')",
        [(f"s{d}", f"2026-12-{d}T08:00:00") for d in range(11, 19)],
    )
    conn.commit()
    rebuild(Database(lambda: conn))
    client = _client(rider)
    page = client.get("/").text
    assert 'data-share-image="streak:days"' in page
    assert 'class="streak-line"' in page and "Your best yet" in page
    reply = client.get("/share.png", params={"key": "streak:days"})
    assert reply.status_code == 200
