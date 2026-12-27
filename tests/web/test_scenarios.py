"""The dashboard and Settings, as each of the made-up riders in scenarios.py."""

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
