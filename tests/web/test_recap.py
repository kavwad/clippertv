"""The season recap's page and images, and the way in from the dashboard."""

from datetime import datetime

import pytest
from bs4 import BeautifulSoup
from fastapi.testclient import TestClient

from clippertv.data.db import Database
from clippertv.derive.rebuild import rebuild
from clippertv.web import routes
from clippertv.web.main import app
from tests.web.test_dashboard_load import _client, env, rider  # noqa: F401


@pytest.fixture
def regular(env, rider):  # noqa: F811
    """Someone with a recap for 2026, but too few rides in 2025."""
    store, conn, _db = env
    for i in range(30):
        year, month = (2025, 12) if i < 4 else (2026, i % 9 + 1)
        conn.execute(
            "INSERT INTO raw_csv (trip_id, account_number, start_datetime,"
            " start_location, fare, operator, last_seen)"
            " VALUES (?, '900', ?, 'Haight/Noriega', 2.5, 'Muni',"
            " '2026-12-19 10:00:00')",
            [f"y{i}", f"{year}-{month:02}-{i % 28 + 1:02}T08:00:00"],
        )
    conn.commit()
    rebuild(Database(lambda: conn))
    store.record_fetch_success(rider.id, datetime(2026, 12, 19, 13))
    return rider


def _soup(reply) -> BeautifulSoup:
    assert reply.status_code == 200
    return BeautifulSoup(reply.text, "html.parser")


def _on(monkeypatch, day: datetime) -> None:
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return day.replace(tzinfo=tz)

    monkeypatch.setattr(routes, "datetime", Clock)


def test_the_page_has_every_card_and_shares_only_some(env, regular):  # noqa: F811
    client = _client(regular)
    reply = client.get("/recap/2026")
    assert "no-store" in reply.headers["cache-control"]
    page = _soup(reply)
    cards = {c["data-card"]: c.has_attr("data-share") for c in page.select("section")}
    assert cards["rides"] and cards["end"]
    assert cards["type"] is False and cards["bill"] is False
    assert "race" not in cards  # nobody to race
    assert len(page.select("#line i")) == len(cards)
    ids = [el["id"] for el in page.select("[id]")]
    assert len(ids) == len(set(ids))
    for card, shareable in cards.items():
        image = client.get(f"/recap/2026/{card}.png")
        assert image.status_code == (200 if shareable else 404), card
        if shareable:
            assert image.content.startswith(b"\x89PNG")
            assert "no-store" in image.headers["cache-control"]


def test_only_the_riders_own_years(env, regular):  # noqa: F811
    store, _conn, _db = env
    client = _client(regular)
    for year in (2025, 2031, 99999):  # four rides, none, not a year
        reply = client.get(f"/recap/{year}", follow_redirects=False)
        assert reply.status_code == 303 and reply.headers["location"] == "/"
        assert client.get(f"/recap/{year}/rides.png").status_code == 404

    stranger = _client(store.create_user("b@example.com"))
    reply = stranger.get("/recap/2026", follow_redirects=False)
    assert reply.status_code == 303
    assert stranger.get("/recap/2026/rides.png").status_code == 404

    signed_out = TestClient(app)
    for path in ("/recap/2026", "/recap/2026/rides.png"):
        reply = signed_out.get(path, follow_redirects=False)
        assert reply.status_code in (302, 303, 307)
        assert reply.headers["location"].startswith("/login")


def test_the_dashboard_points_to_it_from_december(env, regular, monkeypatch):  # noqa: F811
    client = _client(regular)

    def look(day):
        _on(monkeypatch, day)
        page = _soup(client.get("/"))
        links = [a["href"] for a in page.select("#annual .fine-print a")]
        return page.select_one("#recap .news"), links

    assert look(datetime(2026, 11, 30, 23)) == (None, [])
    strip, links = look(datetime(2026, 12, 1, 0, 5))
    assert strip.select_one("a")["href"] == "/recap/2026"
    assert links == ["/recap/2026"]

    keys = [i["value"] for i in strip.select("input[name=keys]")]
    assert client.post("/news/seen", data={"keys": keys}).status_code == 200
    # Closed for good, but still under By year.
    assert look(datetime(2027, 1, 2)) == (None, ["/recap/2026"])


def test_the_strip_goes_when_january_does(env, regular, monkeypatch):  # noqa: F811
    _on(monkeypatch, datetime(2027, 2, 1))
    page = _soup(_client(regular).get("/"))
    assert page.select_one("#recap .news") is None
    assert page.select("#annual .fine-print a")
