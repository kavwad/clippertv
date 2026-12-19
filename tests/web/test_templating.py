"""Static asset URLs carry a content fingerprint so deploys bust caches."""

from pathlib import Path

from clippertv.web.templating import make_templates, static_fingerprint, static_url


def test_fingerprint_changes_with_contents(tmp_path: Path) -> None:
    (tmp_path / "style.css").write_text("body { color: red; }")
    before = static_fingerprint(tmp_path)
    assert static_fingerprint(tmp_path) == before

    (tmp_path / "style.css").write_text("body { color: blue; }")
    assert static_fingerprint(tmp_path) != before


def test_templates_link_fingerprinted_assets() -> None:
    assert make_templates().env.globals["static"] is static_url
    url = static_url("style.css")
    assert url.startswith("/static/style.css?v=")
    assert len(url.rsplit("=", 1)[1]) == 10


def test_tab_title_spells_out_the_name():
    from fastapi.testclient import TestClient

    from clippertv.web.main import app

    html = TestClient(app).get("/").text
    assert "<title>Clipper Transit Viewer</title>" in html
    assert 'name="robots" content="noindex' in html
