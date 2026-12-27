"""The dashboard and Settings, as each of the made-up riders in scenarios.py."""

import pytest
from bs4 import BeautifulSoup
from fastapi.testclient import TestClient

from clippertv.web.cf_access import HEADER_NAME
from clippertv.web.main import app
from tests.scenarios import SCENARIOS, Scenario, world


def _words(node) -> str:
    return " ".join(node.get_text(" ").split())


@pytest.mark.parametrize("which", SCENARIOS, ids=lambda s: s.name)
def test_scenario(which: Scenario) -> None:
    with world(which) as user:
        client = TestClient(app, headers={HEADER_NAME: user.email})
        response = client.get("/")
        assert response.status_code == 200
        assert client.get("/settings").status_code == 200
        page = BeautifulSoup(response.text, "html.parser")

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
