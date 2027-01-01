"""The dashboard and Settings, as each of the made-up riders in scenarios.py."""

from dataclasses import replace
from datetime import date

import pytest
from bs4 import BeautifulSoup
from fastapi.testclient import TestClient

from clippertv.web.cf_access import HEADER_NAME
from clippertv.web.main import app
from tests.scenarios import SCENARIOS, Scenario, world


def _words(node) -> str:
    return " ".join(node.get_text(" ").split())


def _dollars(text: str) -> float:
    return float(text.strip().lstrip("$").replace(",", ""))


def _numbers_match_their_lists(client: TestClient, page: BeautifulSoup) -> None:
    """Each total at the top opens a rides list that adds up to it."""
    for link in page.select(".top-totals [data-rides]"):
        number = link.select_one("b").text
        reply = client.get(f"/partials/rides?{link['data-rides']}")
        assert reply.status_code == 200
        panel = BeautifulSoup(reply.text, "html.parser")
        rides, fares = (s.text for s in panel.select(".rides-total strong"))
        if number.startswith("$"):
            passes = [_dollars(s.text) for s in panel.select(".ride-passes strong")]
            spent = _dollars(fares) + sum(passes)
            assert spent == pytest.approx(_dollars(number), abs=1), link["data-rides"]
        else:
            assert rides == number, link["data-rides"]


@pytest.mark.parametrize("which", SCENARIOS, ids=lambda s: s.name)
def test_scenario(which: Scenario) -> None:
    with world(which) as user:
        client = TestClient(app, headers={HEADER_NAME: user.email})
        response = client.get("/")
        assert response.status_code == 200
        assert client.get("/settings").status_code == 200
        page = BeautifulSoup(response.text, "html.parser")
        _numbers_match_their_lists(client, page)

    views = page.select("[data-show-view]")
    assert tuple(_words(v) for v in views) == which.views
    top = " ".join(_words(part) for part in page.select(".top-totals, .summary"))
    for text in which.shows:
        assert text in top
    for text in which.hides:
        assert text not in top
    for bad in ("None", "N/A", "nan", "$-"):
        assert bad not in top.split()
    for text in which.page:
        assert text in _words(page)
    # Every view fills the same spots, so switching never leaves a hole.
    shown = {v["data-show-view"] for v in views} or (
        {"month"} if page.select(".top-totals") else set()
    )
    for spot in page.select(".top-totals, .ledger-views"):
        assert {v["data-view"] for v in spot.select("[data-view]")} == shown


@pytest.mark.parametrize(
    ("today", "at", "asked"),
    [
        # Already January in UTC.
        (date(2026, 12, 31), (16, 37), False),
        (date(2026, 12, 31), (23, 59), False),
        (date(2027, 1, 1), (0, 0), True),
    ],
)
def test_bank_cards_are_due_once_the_month_is_over_here(today, at, asked) -> None:
    [which] = [s for s in SCENARIOS if s.name == "bank-cards-due"]
    with world(replace(which, today=today, at=at)) as user:
        client = TestClient(app, headers={HEADER_NAME: user.email})
        page = BeautifulSoup(client.get("/").text, "html.parser")
        banners = page.select_one("#banners")
        assert ("December bank card rides" in _words(banners)) is asked
        # Saying there were none settles it, one card at a time.
        for button in banners.select("[hx-post^='/bank-cards/']"):
            left = client.post(button["hx-post"]).text
        if asked:
            assert "bank card rides" not in left


def test_no_rides_last_month_can_be_said_in_settings() -> None:
    [which] = [s for s in SCENARIOS if s.name == "bank-cards-due"]
    with world(which) as user:
        client = TestClient(app, headers={HEADER_NAME: user.email})

        def rows(html: str):
            soup = BeautifulSoup(html, "html.parser")
            return soup, soup.select("[hx-post$='/no-rides']")

        page, [visa, phone] = rows(client.get("/settings").text)
        assert _words(visa) == "I didn’t ride with it in December"
        assert "Time for a new upload!" in _words(page.select_one("#bank-status"))

        # Renaming a card doesn't lose its button; a hidden one needs no upload.
        card = visa["hx-target"].removeprefix("#card-")
        url = f"/settings/cards/{card}"
        assert rows(client.post(f"{url}/rename", data={"card_name": "V"}).text)[1]
        hide, show = ({"hidden": h} for h in ("true", "false"))
        assert not rows(client.post(f"{url}/visibility", data=hide).text)[1]
        assert rows(client.post(f"{url}/visibility", data=show).text)[1]

        done, left = rows(client.post(visa["hx-post"]).text)
        assert "No rides in December" in _words(done) and not left
        assert "Time for a new upload!" in _words(done)  # Phone is still due
        assert "rides for Phone!" in client.get("/").text
        done, _ = rows(client.post(phone["hx-post"]).text)
        assert "Time for a new upload!" not in _words(done)
        assert "bank card rides for" not in client.get("/").text

        # Nobody else can say it.
        other = TestClient(app, headers={HEADER_NAME: "other@example.com"})
        assert other.post(visa["hx-post"]).status_code == 404


def test_a_line_s_rides_dont_list_passes() -> None:
    [which] = [s for s in SCENARIOS if s.name == "monthly-pass"]
    with world(which) as user:
        client = TestClient(app, headers={HEADER_NAME: user.email})
        year = client.get("/partials/rides?period=2026").text
        line = client.get("/partials/rides?period=2026&line=Muni:7").text
        ever = client.get("/partials/rides?category=All+transit").text
    assert year.count("Muni-Only Pass") == 12
    assert "Muni-Only Pass" not in line
    # All time is one line, not one a month.
    assert ever.count("Muni-Only Pass") == 1 and "× 17" in ever
