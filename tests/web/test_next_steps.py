"""Doing the next thing on the spot: banners that act, totals that open rides."""

import json
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest
from bs4 import BeautifulSoup

from clippertv.derive.modes import LYFT_BIKE
from clippertv.ingest.clipper import AccountCard
from clippertv.scheduler.first_import import import_user
from clippertv.scheduler.service import IngestionResult
from clippertv.web.routes import catch_up_state
from tests.web.test_dashboard_load import _client, _ride, env, rider  # noqa: F401

FORM = {"clipper_email": "c@example.com", "clipper_password": "new"}
NOW = datetime.now(UTC).replace(tzinfo=None)


def _page(client, path="/") -> BeautifulSoup:
    return BeautifulSoup(client.get(path).text, "html.parser")


def _words(node) -> str:
    return " ".join(node.get_text(" ").split())


# --- Races ---


def _answered(response) -> dict:
    return json.loads(response.headers["HX-Trigger-After-Settle"])["race-answered"]


def test_a_race_is_accepted_from_the_banner_and_the_asker_told(env, rider):  # noqa: F811
    store = env[0]
    bob = store.create_user("bob@example.com")
    store.invite_to_compare(bob, rider.email)
    client = _client(rider)
    ask = _page(client).select_one("#banners form")

    done = client.post(ask["hx-post"], data={"answer": "accept"})
    assert _answered(done) == {"accepted": True, "left": 0}
    assert "wants to race" not in done.text
    assert store.get_links(rider)

    # The one who accepted knows; the one who asked is told, once.
    assert "accepted" not in _words(_page(client).select_one("#banners"))
    asker = _client(bob)
    banner = _page(asker).select_one("#banners")
    assert "accepted. The race is on!" in _words(banner)
    ids = [i["value"] for i in banner.select("input[name=ids]")]
    # Someone else can't mark it read.
    client.post("/race-accepted/seen", data={"ids": ids})
    assert "accepted" in _words(_page(asker).select_one("#banners"))
    seen = asker.post("/race-accepted/seen", data={"ids": ids, "look": "1"})
    assert seen.headers["HX-Trigger-After-Settle"] == "race-opened"
    assert "accepted" not in _words(_page(asker).select_one("#banners"))


def test_several_asks_are_answered_one_at_a_time(env, rider):  # noqa: F811
    store = env[0]
    for name in ("Bob", "Cam"):
        friend = store.create_user(f"{name.lower()}@example.com")
        store.set_first_name(friend, name)
        store.invite_to_compare(friend, rider.email)
    client = _client(rider)
    first, second = _page(client).select("#banners form")
    done = client.post(first["hx-post"], data={"answer": "accept"})
    assert _answered(done) == {"accepted": True, "left": 1}
    assert "wants to race" in done.text
    done = client.post(second["hx-post"], data={"answer": "accept"})
    assert _answered(done) == {"accepted": True, "left": 0}

    # Neither has rides, so the Race tab says what it's waiting for.
    standings = _words(_page(client).select_one("#standings"))
    assert "Waiting for their first rides: Bob, Cam." in standings
    assert "See who rides more" not in standings


def test_declining_from_the_banner(env, rider):  # noqa: F811
    store = env[0]
    bob = store.create_user("bob@example.com")
    store.invite_to_compare(bob, rider.email)
    [ask] = store.get_incoming_invites(rider)
    # Only the one asked can answer.
    _client(bob).post(f"/race-asks/{ask.share.id}", data={"answer": "accept"})
    assert not store.get_links(rider)
    done = _client(rider).post(f"/race-asks/{ask.share.id}", data={"answer": "decline"})
    assert _answered(done) == {"accepted": False, "left": 0}
    assert not store.get_incoming_invites(rider) and not store.get_links(rider)


def test_the_race_page_knows_a_rider_without_clipper_has_rides(env, rider):  # noqa: F811
    store = env[0]
    bank = store.create_user("bank@example.com")
    client = _client(bank)
    client.post(f"/race/{rider.handle}", data={"name": "Bea"})
    assert "Connect Clipper" in client.get(f"/race/{rider.handle}").text
    store.create_bank_card(bank.id, "Visa")
    assert "Connect Clipper" not in client.get(f"/race/{rider.handle}").text


# --- A new Clipper password ---


@pytest.fixture
def start():
    with (
        patch(
            "clippertv.web.settings_routes.request_first_import", return_value=True
        ) as start,
        patch(
            "clippertv.web.settings_routes.validate_and_discover",
            return_value=[AccountCard("900")],
        ),
    ):
        yield start


def _behind(store, rider):  # noqa: F811
    store.record_fetch_success(rider.id, NOW - timedelta(days=9))
    store.record_fetch_failure(rider.id, flag_reauth_at=1)


def test_a_fixed_password_fetches_the_missing_days_now(env, rider, start):  # noqa: F811
    store = env[0]
    _behind(store, rider)
    client = _client(rider)
    client.post("/settings/clipper", data=FORM)
    start.assert_called_once_with(rider.id)
    assert "Getting your rides since" in client.get("/").text
    assert client.get("/api/freshness").json()["pending"] is True

    # Fetched, but not on the dashboard until the rebuild is done.
    store.record_fetch_success(rider.id, NOW + timedelta(seconds=5))
    assert "Getting your rides since" in client.get("/").text
    with (
        patch("clippertv.scheduler.service.run_ingestion") as run,
        patch("clippertv.data.user_store.UserStore.from_env", return_value=store),
    ):
        run.return_value = [IngestionResult(account="x", new_rows=0, error="no")]
        import_user(rider.id, 7)
        assert store.get_user_by_id(rider.id).catch_up_at
        run.return_value = [IngestionResult(account="x", new_rows=1)]
        import_user(rider.id, 7)
    assert run.call_args.kwargs["whole_gap"] is True
    assert "Getting your rides since" not in client.get("/").text


def test_a_failed_catch_up_can_be_tried_again(env, rider, start):  # noqa: F811
    store = env[0]
    _behind(store, rider)
    client = _client(rider)
    start.return_value = False
    client.post("/settings/clipper", data=FORM)
    assert "Clipper isn't answering, so rides since" in client.get("/").text
    start.return_value = True
    assert "Getting your rides since" in client.post("/settings/clipper/retry").text
    # A run that died without a word isn't waited for forever.
    user = store.get_user_by_id(rider.id)
    old = user.model_copy(update={"catch_up_at": NOW - timedelta(hours=2)})
    assert catch_up_state(old) == "late"


def test_another_clipper_account_gets_its_whole_history(env, rider, start):  # noqa: F811
    store = env[0]
    store.record_fetch_success(rider.id, NOW)
    client = _client(rider)
    # The same login again has nothing to fetch.
    client.post("/settings/clipper", data=FORM)
    start.assert_not_called()
    client.post("/settings/clipper", data={**FORM, "clipper_email": "d@example.com"})
    start.assert_called_once_with(rider.id)
    assert store.get_user_by_id(rider.id).last_fetched_at is None

    # Disconnected first, new cards are the sign.
    store.record_fetch_success(rider.id, NOW)
    store.disconnect_clipper(rider.id)
    client.post("/settings/clipper", data=FORM)
    assert store.get_user_by_id(rider.id).last_fetched_at is not None
    store.disconnect_clipper(rider.id)
    with patch(
        "clippertv.web.settings_routes.validate_and_discover",
        return_value=[AccountCard("901")],
    ):
        client.post("/settings/clipper", data=FORM)
    assert store.get_user_by_id(rider.id).last_fetched_at is None


# --- Bank cards ---


def test_no_rides_last_month_closes_the_upload_nudge(env, rider):  # noqa: F811
    store = env[0]
    visa = store.create_bank_card(rider.id, "Visa")
    store.create_bank_card(rider.id, "Phone")
    other = store.create_user("o@example.com")
    client = _client(rider)
    _client(other).post(f"/bank-cards/{visa.id}/no-rides")
    buttons = _page(client).select("#banners [hx-post^='/bank-cards/']")
    assert len(buttons) == 2 and _words(buttons[0]).startswith(
        "I didn’t ride with Visa in"
    )
    left = client.post(buttons[0]["hx-post"]).text
    assert "rides for Phone!" in left
    client.post(buttons[1]["hx-post"])
    assert "bank card rides for" not in client.get("/").text

    # With nothing else to ride on, that's no transit at all.
    bank_only = store.create_user("bank@example.com")
    store.create_bank_card(bank_only.id, "Visa")
    banner = _page(_client(bank_only)).select_one("#banners")
    assert banner.select_one("a.button")["href"] == "/settings#bank-cards"
    assert "I didn’t ride transit in" in _words(banner)


# --- Numbers that open their rides ---


def _opens(client, node) -> str:
    return _words(_page(client, "/partials/rides?" + node["data-rides"]))


def test_totals_open_the_rides_they_count(env, rider):  # noqa: F811
    store, conn, _db = env
    client = _client(rider)
    page = _page(client)
    for link in (
        page.select_one(".totals [data-rides]"),
        page.select_one("#monthly-trips tbody td [data-rides]"),
    ):
        assert "December 2026 1 ride" in _opens(client, link)

    # Lyft Bike isn't in the page's totals, so it isn't in what they open.
    store.client.execute(
        "INSERT INTO clipper_cards (id, user_id, account_number, card_name,"
        " created_at, kind) VALUES ('b', ?, ?, 'Lyft Bike', '2026-01-01', 'lyft')",
        [rider.id, f"lyftbike:{rider.id}"],
    )
    cols = [r[1] for r in conn.execute("PRAGMA table_info(boardings)").fetchall()]
    row = dict(
        zip(cols, conn.execute("SELECT * FROM boardings").fetchone(), strict=True)
    )
    row |= {"id": 999, "account_number": f"lyftbike:{rider.id}"}
    row |= {"operator": LYFT_BIKE, "mode": LYFT_BIKE, "ts": "2026-12-03T08:00:00"}
    marks = ", ".join("?" * len(row))
    conn.execute(
        f"INSERT INTO boardings ({', '.join(row)}) VALUES ({marks})",
        list(row.values()),
    )
    conn.execute(
        "INSERT INTO monthly_totals (account_number, period, category, boardings,"
        " journeys, fares, passes, adjustments)"
        " VALUES (?, '2026-12', ?, 1, 1, 3, 0, 0)",
        [f"lyftbike:{rider.id}", LYFT_BIKE],
    )
    conn.commit()
    page = _page(client)
    total = page.select_one(".totals [data-rides]")
    assert "1 ride" in _words(total)
    assert "All transit" in _opens(client, total)
    assert "December 2026 1 ride" in _opens(client, total)
    month = page.select_one("#monthly-trips tbody td [data-rides]")
    assert "December 2026 2 rides" in _opens(client, month)


def test_rides_of_a_day_or_a_week(env, rider):  # noqa: F811
    _ride(env[1], "t3", "2026-12-05T08:00:00")
    client = _client(rider)

    def panel(period):
        return _words(_page(client, f"/partials/rides?period={period}"))

    assert "December 5, 2026 1 ride" in panel("2026-12-05")
    assert "Week of November 29, 2026 2 rides" in panel("week:2026-11-29")
    assert client.get("/partials/rides?period=week:nope").status_code == 400


# --- What's left ---


def test_reach_lists_whats_left_and_whats_been_ridden(env, rider):  # noqa: F811
    conn = env[1]
    for trip_id, op, start, end in (
        ("b1", "BART", "Civic Center / UN Plaza", "Fruitvale"),
        ("b2", "SamTrans", "ECR", None),
    ):
        conn.execute(
            "INSERT INTO raw_csv (trip_id, account_number, start_datetime,"
            " start_location, end_location, fare, operator, last_seen) VALUES"
            " (?, '900', '2026-12-04T08:00:00', ?, ?, 4, ?, '2026-12-19 10:00:00')",
            [trip_id, start, end, op],
        )
    conn.commit()
    _ride(conn, "t4", "2026-12-06T08:00:00")
    client = _client(rider)
    buttons = _page(client).select(".route-coverage .cov-num[data-reach]")
    assert len(buttons) == 2
    for button in buttons:
        seen, _, total = _words(button).partition(" of ")
        page = _page(client, f"/partials/reach?system={button['data-reach']}")
        ridden = page.select(".reach-tile.is-ridden")
        assert len(ridden) == int(seen)
        left = page.select(".reach-tile:not(.is-ridden)")
        assert len(left) == int(total) - int(seen)
        down = _words(page.select_one(".reach-poster p"))
        assert down == f"{len(ridden)} down, {len(left)} to go"
        assert _opens(client, ridden[0])
    # Every system: the ridden ones open their own.
    page = _page(client, "/partials/reach")
    ridden = [b.get("data-reach") for b in page.select(".reach-tile.is-ridden")]
    assert {"BART", "SamTrans"} <= set(ridden)
    left = page.select(".reach-tile:not(.is-ridden)")
    down = _words(page.select_one(".reach-poster p"))
    assert down == f"{len(ridden)} down, {len(left)} to go"
    assert client.get("/partials/reach?system=Nope").status_code == 404
