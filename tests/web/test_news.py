"""The dashboard's news strip: shown once there's news, gone once dismissed."""

from datetime import datetime

from bs4 import BeautifulSoup

from clippertv.data.db import Database
from clippertv.derive.rebuild import rebuild
from tests.web.test_dashboard_load import _client, env, rider  # noqa: F401


def _land(conn, *rides) -> None:
    """Rides Clipper has sent: (trip id, time, operator, place)."""
    for trip_id, when, operator, place in rides:
        conn.execute(
            "INSERT INTO raw_csv (trip_id, account_number, start_datetime,"
            " start_location, fare, operator, last_seen)"
            " VALUES (?, '900', ?, ?, 2.5, ?, '2026-12-19 10:00:00')",
            [trip_id, when, place, operator],
        )
    conn.commit()
    rebuild(Database(lambda: conn))


HISTORY = ("h1", "2026-06-03T08:00:00", "Muni", "Haight/Noriega")
SAMTRANS = ("s1", "2026-12-18T09:00:00", "SamTrans", "ECR")


def _strip(client):
    page = BeautifulSoup(client.get("/").text, "html.parser")
    return page.select_one("#news .news"), page


def test_news_shows_until_dismissed(env, rider):  # noqa: F811
    store, conn, _db = env
    _land(conn, HISTORY)
    store.record_fetch_success(rider.id, datetime(2026, 12, 10, 13))
    client = _client(rider)
    assert _strip(client)[0] is None

    _land(conn, SAMTRANS)
    store.record_fetch_success(rider.id, datetime(2026, 12, 19, 13))
    strip, page = _strip(client)
    assert "SamTrans" in strip.select_one(".news-title").text
    opens = strip.select_one(".news-title [data-rides]")["data-rides"]
    assert "ECR" in client.get(f"/partials/rides?{opens}").text
    assert [t.text for t in page.select(".ride-first")] == ["New system"]

    keys = [i["value"] for i in strip.select("input[name=keys]")]
    done = client.post("/news/seen", data={"keys": keys})
    assert done.status_code == 200 and 'id="news"' in done.text
    strip, page = _strip(client)
    assert strip is None
    # The ride keeps its tag.
    assert page.select(".ride-first")


def test_a_first_import_brings_no_news(env, rider):  # noqa: F811
    store, conn, _db = env
    _land(conn, HISTORY, SAMTRANS)
    client = _client(rider)
    assert _strip(client)[0] is None  # still importing
    store.record_fetch_success(rider.id, datetime(2026, 12, 19, 13))
    assert _strip(client)[0] is None
