"""Tests for the cross-site (CSRF) request guard."""

import pytest
from starlette.applications import Starlette
from starlette.responses import PlainTextResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from clippertv.web.same_origin import SameOriginMiddleware

PUBLIC = "https://transit.example.com"


def _ok(_request):
    return PlainTextResponse("ok")


@pytest.fixture
def client() -> TestClient:
    app = Starlette(routes=[Route("/", _ok, methods=["GET", "POST", "DELETE"])])
    app.add_middleware(SameOriginMiddleware, trusted_origins=[PUBLIC])
    # Host is the Modal origin, as it is behind the Cloudflare Worker.
    return TestClient(app, base_url="https://origin.modal.run")


@pytest.mark.parametrize("site", ["same-origin", "none"])
def test_post_from_own_page_allowed(client, site):
    resp = client.post("/", headers={"Sec-Fetch-Site": site})
    assert resp.status_code == 200


@pytest.mark.parametrize("site", ["cross-site", "same-site"])
def test_post_from_other_site_refused(client, site):
    resp = client.post("/", headers={"Sec-Fetch-Site": site})
    assert resp.status_code == 403


def test_delete_from_other_site_refused(client):
    resp = client.delete("/", headers={"Sec-Fetch-Site": "cross-site"})
    assert resp.status_code == 403


def test_get_from_other_site_allowed(client):
    # Links from elsewhere must still open the dashboard.
    resp = client.get("/", headers={"Sec-Fetch-Site": "cross-site"})
    assert resp.status_code == 200


def test_fetch_site_wins_over_matching_origin(client):
    resp = client.post("/", headers={"Sec-Fetch-Site": "cross-site", "Origin": PUBLIC})
    assert resp.status_code == 403


@pytest.mark.parametrize("origin", [PUBLIC, "HTTPS://Transit.Example.com"])
def test_origin_of_public_url_allowed(client, origin):
    assert client.post("/", headers={"Origin": origin}).status_code == 200


def test_origin_of_own_host_allowed(client):
    resp = client.post("/", headers={"Origin": "https://origin.modal.run"})
    assert resp.status_code == 200


@pytest.mark.parametrize(
    "origin", ["https://evil.example", "null", "http://transit.example.com"]
)
def test_foreign_origin_refused(client, origin):
    assert client.post("/", headers={"Origin": origin}).status_code == 403


def test_non_browser_request_allowed(client):
    # No Sec-Fetch-Site or Origin: curl or a script, which can't carry a forgery.
    assert client.post("/").status_code == 200
