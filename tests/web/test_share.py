"""Share images over HTTP: signed in only, and only the rider's own rides."""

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
