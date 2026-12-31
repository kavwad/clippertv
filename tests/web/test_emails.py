"""The unsubscribe page, the switches in Settings, and noticing who's watching."""

from datetime import date

import pytest
from fastapi.testclient import TestClient

from clippertv.data.db import Database
from clippertv.mail.store import ensure_token, set_switch, settings_by_token
from clippertv.web.cf_access import HEADER_NAME
from clippertv.web.main import app
from tests.scenarios import Scenario, World, world


def _seed(w: World):
    user = w.rider()
    w.ride(user, date(2026, 12, 20))
    return user


@pytest.fixture
def user():
    with world(Scenario("one", "", _seed, date(2026, 12, 27))) as user:
        yield user


@pytest.fixture
def db(user) -> Database:
    from clippertv.web.deps import get_db

    return app.dependency_overrides[get_db]()


def _off(db: Database, token: str) -> set[str]:
    found = settings_by_token(db, token)
    assert found
    return set(found.off)


def test_unsubscribing_needs_no_sign_in_but_does_need_the_button(user, db) -> None:
    token = ensure_token(db, user.id)
    client = TestClient(app)
    page = client.get(f"/email/{token}")
    assert page.status_code == 200 and "Unsubscribe from all" in page.text
    assert user.email not in page.text and "Robin" not in page.text
    assert _off(db, token) == set()  # a mail scanner opening it changes nothing

    # What Gmail's own button sends: no cookie, no Origin.
    done = client.post(
        f"/email/{token}/unsubscribe?kind=month",
        data={"List-Unsubscribe": "One-Click"},
    )
    assert done.status_code == 200 and "unsubscribed from “Your month”" in done.text
    assert _off(db, token) == {"month"}
    client.post(f"/email/{token}/unsubscribe?kind=month")  # twice is fine
    assert _off(db, token) == {"month"}


def test_one_button_turns_everything_off(user, db) -> None:
    token = ensure_token(db, user.id)
    client = TestClient(app)
    done = client.post(f"/email/{token}/unsubscribe")
    assert _off(db, token) == {"month", "race", "account"}
    assert "You’re unsubscribed from all emails." in done.text
    # Nothing left to turn off, but each can come back.
    assert "Unsubscribe from all" not in done.text
    assert done.text.count('role="switch"') == 3 and " checked\n" not in done.text


def test_the_switches_work_from_the_email_too(user, db) -> None:
    token = ensure_token(db, user.id)
    client = TestClient(app)
    assert client.post(f"/email/{token}", data={"kind": "race"}).status_code == 204
    assert _off(db, token) == {"race"}
    client.post(f"/email/{token}", data={"kind": "race", "on": "true"})
    assert _off(db, token) == set()
    assert client.post(f"/email/{token}", data={"kind": "token"}).status_code == 404


def test_a_made_up_token_gets_nowhere(user) -> None:
    client = TestClient(app)
    assert client.get("/email/nope").status_code == 404
    assert client.post("/email/nope/unsubscribe").status_code == 404
    assert client.post("/email/nope", data={"kind": "race"}).status_code == 404


def test_the_token_stays_out_of_the_log(user, db, caplog) -> None:
    token = ensure_token(db, user.id)
    with caplog.at_level("INFO"):
        TestClient(app).get(f"/email/{token}")
    said = [getattr(r, "fields", {}) for r in caplog.records]
    assert any(f.get("path") == "/email/<handle>" for f in said)
    assert token not in str(said)


def test_settings_has_the_switches(user, db) -> None:
    client = TestClient(app, headers={HEADER_NAME: user.email})
    set_switch(db, user.id, "race", False)
    page = client.get("/settings").text
    assert page.count('role="switch"') == 3
    assert page.count(" checked\n") == 2
    client.post("/settings/emails", data={"kind": "race", "on": "true"})
    assert client.get("/settings").text.count(" checked\n") == 3
    assert client.post("/settings/emails", data={"kind": "x"}).status_code == 404


def _seen(db: Database, user) -> str | None:
    row = db.execute("SELECT import_seen_at FROM users WHERE id = ?", [user.id])
    return row.fetchone()[0]


def test_only_someone_looking_has_seen_their_import(user, db) -> None:
    client = TestClient(app, headers={HEADER_NAME: user.email})
    client.get("/api/freshness?away=1")  # open, but nobody has touched it
    client.get("/")  # the open page fetching itself again
    assert _seen(db, user) is None
    client.get("/api/freshness")
    seen = _seen(db, user)
    assert seen
    db.execute("UPDATE users SET import_seen_at = '2026-12-01 00:00:00'")
    client.get("/", headers={"Sec-Fetch-Mode": "navigate"})
    assert _seen(db, user) == "2026-12-01 00:00:00"  # written once, ever


def test_opening_the_dashboard_counts(user, db) -> None:
    client = TestClient(app, headers={HEADER_NAME: user.email})
    client.get("/", headers={"Sec-Fetch-Mode": "navigate"})
    assert _seen(db, user)


def test_nothing_is_written_while_the_import_runs(user, db) -> None:
    db.execute("UPDATE users SET last_fetched_at = NULL, import_done_at = NULL")
    client = TestClient(app, headers={HEADER_NAME: user.email})
    client.get("/api/freshness")
    assert _seen(db, user) is None


def test_an_empty_dashboard_isnt_the_import_seen(user, db) -> None:
    """Clipper can send the rides hours later, and they'll want to hear of it."""
    db.execute("DELETE FROM raw_csv")
    client = TestClient(app, headers={HEADER_NAME: user.email})
    client.get("/", headers={"Sec-Fetch-Mode": "navigate"})
    assert _seen(db, user) is None
