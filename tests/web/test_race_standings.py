"""The rider's place among friends, wherever the dashboard says it."""

import json
import re
from datetime import date, datetime

import libsql
import pytest
from bs4 import BeautifulSoup
from fastapi.testclient import TestClient

from clippertv.analytics.standings import Racer, standing
from clippertv.auth.crypto import CredentialEncryption
from clippertv.data.db import Database
from clippertv.data.migrate import migrate
from clippertv.data.queries import QueryLayer
from clippertv.data.user_store import UserStore
from clippertv.derive.rebuild import rebuild
from clippertv.share.build import ShareData
from clippertv.web import auth as web_auth
from clippertv.web import routes
from clippertv.web.cf_access import HEADER_NAME, AccessVerifier
from clippertv.web.deps import get_queries, get_user_store
from clippertv.web.main import app

NOVEMBER = ("2026-11", "2026-11")


@pytest.fixture
def store(monkeypatch):
    conn = libsql.connect(":memory:")
    migrate(conn)
    store = UserStore(
        client=conn, crypto=CredentialEncryption(CredentialEncryption.generate_key())
    )
    app.dependency_overrides[get_user_store] = lambda: store
    app.dependency_overrides[get_queries] = lambda: QueryLayer(conn)
    monkeypatch.setattr(web_auth.EnvConfig, "CF_ACCESS_TEAM_DOMAIN", "t.example")
    monkeypatch.setattr(web_auth.EnvConfig, "CF_ACCESS_AUD", "aud")
    monkeypatch.setattr(AccessVerifier, "email_from_token", lambda _self, t: t)
    monkeypatch.setattr(routes, "_today", lambda: date(2026, 12, 25))
    yield store
    app.dependency_overrides.clear()


def _rider(store, name: str, months: dict[str, int], fetched=(2026, 12, 25, 13)):
    user = store.create_user(f"{name.lower()}@example.com")
    store.update_user_name(user.id, name)
    store.set_clipper_credentials(user.id, "c@example.com", "pw")
    if fetched:
        store.record_fetch_success(user.id, datetime(*fetched))
    account = f"acct-{name}"
    store.discover_and_sync_cards(user.id, [account])
    for month, rides in months.items():
        for i in range(rides):
            store.client.execute(
                "INSERT INTO raw_csv (trip_id, account_number, start_datetime, fare,"
                " operator) VALUES (?, ?, ?, 2.5, 'BART')",
                [f"{account}-{month}-{i}", account, f"{month}-0{i % 9 + 1}T08:00:00"],
            )
    store.client.commit()
    rebuild(Database(lambda: store.client))
    return store.get_user_by_id(user.id)


def _link(store, user, friend) -> None:
    store.invite_to_compare(user, friend.email)
    [invite] = store.get_incoming_invites(friend)
    store.accept_invite(friend, invite.share.id)


def _get(user, path="/"):
    return TestClient(app, headers={HEADER_NAME: user.email}).get(path)


def _page(user) -> BeautifulSoup:
    return BeautifulSoup(_get(user).text, "html.parser")


def _words(node) -> str:
    return " ".join(node.get_text(" ").split())


def _firsts(page) -> list[str]:
    return json.loads(page.select_one("#chart-data").string)["trips"]["firsts"]


def test_every_spot_agrees(store):
    sam = _rider(store, "Sam", {"2026-10": 5, "2026-11": 2, "2026-12": 4})
    maya = _rider(store, "Maya", {"2026-10": 1, "2026-11": 8, "2026-12": 6})
    theo = _rider(store, "Theo", {"2026-10": 2, "2026-11": 1, "2026-12": 1})
    for friend in (maya, theo):
        _link(store, sam, friend)
    page = _page(sam)

    assert _words(page.select_one(".race-line")) == "2nd 2 behind Maya"
    year = page.select("[data-open-race=year]")
    assert [_words(link) for link in year] == ["2nd 4 behind Maya"]
    assert year[0]["aria-label"] == "2nd, 4 behind Maya"
    boards = {
        b["data-board-for"]: [
            re.sub(r" rides?$", "", _words(li)) for li in b.select("li")
        ]
        for b in page.select(".board")
    }
    assert boards["month"] == ["1st Maya 6", "2nd Sam 4", "3rd Theo 1"]
    assert boards["year"] == ["1st Maya 15", "2nd Sam 11", "3rd Theo 4"]
    places = {
        _words(row.td): _words(row.select_one("td.col-race"))
        for row in page.select("#monthly tr, #annual tr")
        if row.select_one("td.col-race")
    }
    assert places == {
        "Dec 2026": "2nd",
        "Nov 2026": "2nd",
        "Oct 2026": "1st",
        "2026": "2nd",
    }
    assert _firsts(page) == ["2026-10"]
    # A person's color is the same on the board and in the chart below it.
    chart = _get(sam, "/api/comparison").json()["datasets"]
    assert {d["label"]: d["borderColor"] for d in chart} == {
        _words(li.select_one(".lane-name")): li["data-rider"]
        for li in page.select("[data-board-for=month] li")
    }


def test_one_friend_needs_no_among(store):
    sam = _rider(store, "Sam", {"2026-12": 4})
    _link(store, sam, _rider(store, "Maya", {"2026-12": 6}))
    assert _words(_page(sam).select_one(".race-line")) == "2nd 2 behind Maya"


def test_the_race_is_the_first_tab_and_the_open_one(store):
    sam = _rider(store, "Sam", {"2026-11": 2})
    store.client.execute(
        "UPDATE raw_csv SET start_location = 'Fruitvale',"
        " end_location = '16th Street / Mission'"
    )
    store.client.commit()
    rebuild(Database(lambda: store.client))
    page = _page(sam)
    tabs = page.select("#dataTabs .tab-btn")
    assert [_words(tab) for tab in tabs] == ["Race", "Routes", "By year", "By month"]
    assert [t["data-tab"] for t in tabs if t["aria-selected"] == "true"] == [
        "comparison"
    ]
    assert [p["id"] for p in page.select(".tab-content.active")] == ["comparison"]


def test_without_friends_there_is_an_invitation_and_no_places(store):
    page = _page(_rider(store, "Sam", {"2026-11": 4, "2026-12": 4}))
    assert _words(page.select_one(".race-line")).startswith("Race your friends:")
    assert not page.select(".board, .col-race, .place")
    assert _firsts(page) == []


def _invites(page) -> dict[str, str | None]:
    """Each invitation's words and the link it shares (None: goes to Settings)."""
    found = page.select("[data-invite], #dashboard-content a[href='/settings#friends']")
    return {
        _words(link): link.get("data-invite")
        for link in found
        if _words(link) != "Settings"
    }


def test_the_dashboard_shares_the_race_link(store):
    sam = _rider(store, "Sam", {"2026-12": 4})
    page = _page(sam)
    assert page.select_one("#standings [data-invite]")
    # style.css shows Send or Copy, whichever applies.
    assert set(_invites(page)) == {
        "Send Copy race link",  # after "Race your friends:"
        "Send Copy race link to friends",
    }
    for url in _invites(page).values():
        assert url.endswith(f"/race/{sam.handle}/{sam.race_code}")

    _link(store, sam, _rider(store, "Maya", {"2026-12": 6}))
    page = _page(sam)
    assert page.select_one("#standings [data-invite]")
    assert not page.select(".panorama [data-invite]")


def test_with_the_race_link_off_invitations_open_settings(store):
    sam = _rider(store, "Sam", {"2026-12": 4})
    store.set_handle(sam.id, "")
    assert _invites(_page(sam)) == {"Turn on race link": None}


def test_a_pending_request_shares_no_places(store):
    sam = _rider(store, "Sam", {"2026-12": 4})
    maya = _rider(store, "Maya", {"2026-12": 6})
    store.invite_to_compare(sam, maya.email)
    for user in (sam, maya):
        assert not _page(user).select(".board, .place")


def test_early_in_a_month_the_line_has_last_months_result(store, monkeypatch):
    monkeypatch.setattr(routes, "_today", lambda: date(2027, 1, 2))
    fetched = (2027, 1, 2, 13)
    sam = _rider(store, "Sam", {"2026-12": 9, "2027-01": 1}, fetched)
    _link(store, sam, _rider(store, "Maya", {"2026-12": 6, "2027-01": 2}, fetched))
    page = _page(sam)
    assert _words(page.select_one(".race-line")) == "1st in December, 3 ahead of Maya"
    # January's race is both the month's and the year's: the year is last year's.
    assert [_words(b) for b in page.select("[data-board]")] == ["December", "2026"]
    race = page.select_one("#monthly tbody tr td.col-race")
    assert _words(race) == "-"


def test_a_friend_still_importing_is_not_in_the_race(store):
    sam = _rider(store, "Sam", {"2026-12": 4})
    _link(store, sam, _rider(store, "Maya", {"2026-12": 6}, fetched=None))
    page = _page(sam)
    assert not page.select(".board, .place, .race-line")


def test_a_friend_whose_rides_are_behind_sits_out(store):
    sam = _rider(store, "Sam", {"2026-12": 4})
    _link(store, sam, _rider(store, "Maya", {"2026-12": 6}))
    _link(store, sam, _rider(store, "Theo", {"2026-10": 9}, (2026, 11, 2, 13)))
    page = _page(sam)
    board = page.select_one("[data-board-for=month]")
    assert [_words(n) for n in board.select(".lane-name")] == ["Maya", "Sam"]
    assert "up to date: Theo." in _words(board)


def test_the_tables_alone_have_no_race_column(store):
    sam = _rider(store, "Sam", {"2026-11": 2})
    tables = _get(sam, "/partials/tables")
    assert tables.status_code == 200
    assert "Nov 2026" in tables.text and "col-race" not in tables.text


def _ride_on(store, name: str, *days: str) -> None:
    for i, day in enumerate(days):
        store.client.execute(
            "INSERT INTO raw_csv (trip_id, account_number, start_datetime, fare,"
            " operator) VALUES (?, ?, ?, 2.5, 'BART')",
            [f"{name}-{day}-{i}", f"acct-{name}", f"{day}T09:00:00"],
        )
    store.client.commit()
    rebuild(Database(lambda: store.client))


def test_passing_a_friend_is_news_to_both(store):
    sam = _rider(store, "Sam", {"2026-12": 1})
    maya = _rider(store, "Maya", {"2026-12": 3})
    _link(store, sam, maya)
    # As if they had raced, and had their rides here, all month.
    store.client.execute("UPDATE comparison_shares SET accepted_at = '2026-12-01'")
    store.client.execute("UPDATE users SET news_from = '2026-12-01 12:00:00'")
    store.client.commit()
    assert not _page(sam).select("#news .news")

    _ride_on(store, "Sam", *["2026-12-20"] * 4)
    strip = _page(sam).select_one("#news .news")
    assert _words(strip.select_one(".news-title")) == "You passed Maya"
    detail = strip.select_one("[data-open-race=month]")
    assert _words(detail) == "You’re in first place for December"
    strip = _page(maya).select_one("#news .news")
    assert _words(strip.select_one(".news-title")) == "Sam passed you"

    store.client.execute("UPDATE comparison_shares SET accepted_at = '2026-12-24'")
    store.client.commit()
    assert not _page(sam).select("#news .news")


def _share(user, key: str):
    return _get(user, f"/share.png?key={key}")


def test_a_month_won_can_be_shared_without_naming_anyone(store):
    sam = _rider(store, "Sam", {"2026-10": 2, "2026-11": 8, "2026-12": 1})
    maya = _rider(store, "Maya", {"2026-10": 5, "2026-11": 6, "2026-12": 4})
    _link(store, sam, maya)
    page = _page(sam)
    assert (
        _words(page.select_one("#standings .race-won")) == "You came 1st in November."
    )
    assert page.select_one(".race-won [data-share-image='race:2026-11']")
    # Only the finished month Sam won: not October (2nd) or December (under way).
    dialog = BeautifulSoup(_get(sam, "/partials/share").text, "html.parser")
    offered = [o["value"] for o in dialog.select("[data-kind=race] option")]
    assert offered == ["race:2026-11"]
    assert _share(sam, "race:2026-11").status_code == 200
    for key in ("race:2026-10", "race:2026-12", "race:2026", "race:", "race:x"):
        assert _share(sam, key).status_code == 404

    assert not _page(maya).select(".race-won")
    assert _share(maya, "race:2026-11").status_code == 404


def test_a_tie_or_no_friends_is_no_win(store):
    sam = _rider(store, "Sam", {"2026-11": 8, "2026-12": 1})
    assert _share(sam, "race:2026-11").status_code == 404
    _link(store, sam, _rider(store, "Maya", {"2026-11": 8, "2026-12": 1}))
    assert not _page(sam).select(".race-won")
    assert _share(sam, "race:2026-11").status_code == 404


def test_the_image_of_a_win_has_no_friends_name_or_number():
    racers = [
        Racer("Sam", "#000000", {"2026-11": 88}, NOVEMBER, None, me=True),
        Racer("Maya", "#111111", {"2026-11": 61}, NOVEMBER, None),
        Racer("Kim", "#222222", {"2026-11": 40}, NOVEMBER, None),
    ]
    place = standing(racers, "2026-11", date(2026, 12, 25))
    assert place
    data = ShareData(
        [("BART", "BART", None, None, None, "2026-11", 88, "2026-11-02T08:00:00")],
        [],
        name="Sam",
        today=date(2026, 12, 24),
        rides_between=lambda _start, _end: 0,
        places=lambda _months: {"2026-11": place},
    )
    svg = data.svg("race:2026-11")
    assert svg
    text = re.findall(r">([^<>]+)</text>", svg)
    assert text[:4] == ["SAM’S RACE, NOVEMBER 2026", "1ST", "OF 3", "88 rides"]
    assert not any(gone in svg for gone in ("Maya", "Kim", ">61", ">40"))
    # Kim, Sam, Maya: each lane to scale.
    ends = [float(x) for x in re.findall(r"M-20 [\d.]+H([\d.]+)", svg)]
    assert ends == pytest.approx([960 * n / 88 for n in (40, 88, 61)], abs=0.1)
