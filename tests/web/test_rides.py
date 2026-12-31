"""The rides feed, tappable totals and the month-to-date headline."""

from functools import partial

import libsql
import pytest
from bs4 import BeautifulSoup
from fastapi.testclient import TestClient

from clippertv.analytics.categories import kept_categories
from clippertv.auth.crypto import CredentialEncryption
from clippertv.data.db import Database
from clippertv.data.migrate import migrate
from clippertv.data.queries import QueryLayer
from clippertv.data.user_store import UserStore
from clippertv.derive.rebuild import rebuild
from clippertv.web import auth as web_auth
from clippertv.web.cf_access import HEADER_NAME, AccessVerifier
from clippertv.web.deps import get_queries, get_user_store
from clippertv.web.main import app

RIDES = [
    # trip id, start, operator, from, to, fare
    ("1", "2026-11-03T08:00:00", "BART", "Fruitvale", "16th St Mission", 4.4),
    ("2", "2026-11-03T08:30:00", "Muni", "Mission", None, 0.0),
    ("3", "2026-11-20T08:00:00", "BART", "Fruitvale", "Embarcadero (BART)", 4.4),
    ("4", "2026-12-02T08:00:00", "BART", "Fruitvale", "16th St Mission", 4.4),
    ("5", "2026-12-04T09:15:00", "Caltrain", "Palo Alto", "4th and King", 7.0),
    ("6", "2026-12-05T12:05:00", "Muni", "Mission", None, 2.85),
]


@pytest.fixture
def store(monkeypatch):
    conn = libsql.connect(":memory:")
    migrate(conn)
    store = UserStore(
        client=conn,
        crypto=CredentialEncryption(CredentialEncryption.generate_key()),
    )
    app.dependency_overrides[get_user_store] = lambda: store
    app.dependency_overrides[get_queries] = lambda: QueryLayer(conn)
    monkeypatch.setattr(web_auth.EnvConfig, "CF_ACCESS_TEAM_DOMAIN", "t.example")
    monkeypatch.setattr(web_auth.EnvConfig, "CF_ACCESS_AUD", "aud")
    monkeypatch.setattr(AccessVerifier, "email_from_token", lambda _self, t: t)
    yield store
    app.dependency_overrides.clear()


def _ingest(store, account: str, rides, fetched: str = "2026-12-06 16:00:00"):
    for trip_id, start, op, src, dst, fare in rides:
        store.client.execute(
            "INSERT INTO raw_csv (trip_id, account_number, start_datetime,"
            " start_location, end_location, fare, operator, last_seen)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [f"{account}-{trip_id}", account, start, src, dst, fare, op, fetched],
        )
    # The card's owner was fetched then, so no first import is under way.
    store.client.execute(
        "UPDATE users SET last_fetched_at = ? WHERE id IN"
        " (SELECT user_id FROM clipper_cards WHERE account_number = ?)",
        [fetched, account],
    )
    store.client.commit()
    conn = store.client
    rebuild(Database(lambda: conn))


@pytest.fixture
def rider(store):
    user = store.create_user("rider@example.com")
    store.set_clipper_credentials(user.id, "clipper@example.com", "pw")
    store.discover_and_sync_cards(user.id, ["100"])
    _ingest(store, "100", RIDES)
    return user


def _client(user) -> TestClient:
    return TestClient(app, headers={HEADER_NAME: user.email})


def test_api_rides_newest_first_and_pages(rider):
    client = _client(rider)
    first = client.get("/api/rides", params={"limit": 4}).json()
    assert [r["operator"] for r in first["rides"]] == [
        "Muni",
        "Caltrain",
        "BART",
        "BART",
    ]
    rest = client.get(
        "/api/rides", params={"limit": 4, "cursor": first["next_cursor"]}
    ).json()
    assert len(rest["rides"]) == 2
    assert rest["next_cursor"] is None
    transfer = rest["rides"][0]
    assert (transfer["mode"], transfer["transfer"], transfer["fare"]) == (
        "Muni Bus",
        True,
        0,
    )


def test_api_rides_filters(rider):
    client = _client(rider)
    nov_bart = client.get(
        "/api/rides", params={"period": "2026-11", "category": "BART"}
    ).json()["rides"]
    assert [r["to"] for r in nov_bart] == ["Embarcadero (BART)", "16th St Mission"]
    at = client.get("/api/rides", params={"location": "16th St Mission"}).json()
    assert len(at["rides"]) == 2
    assert client.get("/api/rides", params={"period": "Nov"}).status_code == 400
    # The last days there are: nothing comes after them.
    for period in ("9999-12", "week:9999-12-31"):
        assert client.get("/api/rides", params={"period": period}).status_code == 400
    assert client.get("/api/rides", params={"card": "999"}).status_code == 404


def test_other_is_every_mode_the_charts_fold_away(rider, monkeypatch):
    from clippertv.web import rides as rides_module

    keep_one = partial(kept_categories, max_categories=1)
    monkeypatch.setattr(rides_module, "kept_categories", keep_one)
    rides = (
        _client(rider).get("/api/rides", params={"category": "Other"}).json()["rides"]
    )
    assert {r["mode"] for r in rides} == {"Muni Bus", "Caltrain"}


def _list(html: str) -> str:
    """Just the ride list, without the filter form's choices."""
    return html[html.index('class="ride-list"') :]


def test_feed_opens_on_the_last_two_days_with_rides(rider):
    html = _client(rider).get("/partials/rides").text
    assert "Recent rides" in html
    html = _list(html)
    assert "12:05p" in html and "Palo Alto" in html  # Dec 5 and Dec 4
    assert "Fruitvale" not in html  # Dec 2 waits for "Load more"
    assert "Load more" in html


def test_recent_rides_are_capped(store, rider, monkeypatch):
    from clippertv.web import rides as rides_module

    monkeypatch.setattr(rides_module, "TABLE_ROWS", 1)
    html = _list(_client(rider).get("/partials/rides").text)
    assert "12:05p" in html and "Palo Alto" not in html
    assert "Load more" in html


def test_filtered_rides_open_as_short_as_every_other_list(rider, monkeypatch):
    from clippertv.web import rides as rides_module

    monkeypatch.setattr(rides_module, "TABLE_ROWS", 2)
    client = _client(rider)
    html = _list(client.get("/partials/rides", params={"period": "2026-11"}).text)
    assert html.count('class="ride-fare"') == 2
    more = html.split('hx-get="')[1].split('"')[0].replace("&amp;", "&")
    assert client.get(more).text.count('class="ride-fare"') == 1


def test_feed_rows(rider):
    html = _client(rider).get("/partials/rides", params={"period": "2026-11"}).text
    assert "Fruitvale" in html and "16th St Mission" in html
    assert "Xfer" in html  # abbreviated pill on the $0 Muni ride after BART
    assert "Free transfer" in html
    assert "8:00a" in html


def test_rows_say_when_the_line_or_route_is_missing(store):
    user = store.create_user("gaps@example.com")
    store.set_clipper_credentials(user.id, "gaps-clipper@example.com", "pw")
    store.discover_and_sync_cards(user.id, ["301"])
    _ingest(
        store,
        "301",
        [
            ("1", "2026-11-03T08:00:00", "Marin Transit", None, None, 2.0),
            ("2", "2026-11-03T12:00:00", "SF Bay Ferry", None, None, 4.6),
            ("3", "2026-11-03T16:00:00", "BART", "Embarcadero", None, 2.4),
        ],
    )
    html = _client(user).get("/partials/rides", params={"period": "2026-11"}).text
    rows = BeautifulSoup(html, "html.parser").select(".ride-where")
    assert [r.get_text(" ", strip=True) for r in rows] == [
        "Embarcadero",
        "Unknown route",  # a ferry runs between two terminals
        "Unknown line",  # a bus runs on a line
    ]


def test_muni_rows_name_the_line(store):
    user = store.create_user("muni@example.com")
    store.set_clipper_credentials(user.id, "muni-clipper@example.com", "pw")
    store.discover_and_sync_cards(user.id, ["300"])
    _ingest(
        store,
        "300",
        [
            ("1", "2026-11-03T08:00:00", "Muni", "Haight/Noriega", None, 2.85),
            ("2", "2026-11-03T09:00:00", "Muni", "Castro", None, 2.85),
            (
                "3",
                "2026-11-03T10:00:00",
                "Muni",
                "Ortega St & 48th Ave (15828)",
                None,
                2.85,
            ),
        ],
    )
    client = _client(user)
    html = _list(client.get("/partials/rides", params={"period": "2026-11"}).text)
    assert "<b>7</b> Haight/Noriega" in html
    assert html.count("Unknown line") == 2  # Castro, and the placeholder stop
    assert 'Unknown line</span><span class="ride-at"> at </span>' in html
    assert "Ortega" not in html
    assert "Rides at Haight/Noriega" not in html  # a line, not a stop
    assert "Rides at Castro" in html
    rides = client.get("/api/rides").json()["rides"]
    assert [(r["route"], r["line"]) for r in rides] == [
        (None, None),
        (None, None),
        ("7", "Haight/Noriega"),
    ]


def test_line_and_trip_filters_and_routes_tab(store):
    user = store.create_user("lines@example.com")
    store.set_clipper_credentials(user.id, "lines-clipper@example.com", "pw")
    store.discover_and_sync_cards(user.id, ["400"])
    _ingest(
        store,
        "400",
        [
            ("1", "2026-11-03T08:00:00", "Muni", "Haight/Noriega", None, 2.85),
            ("2", "2026-11-04T08:00:00", "Muni", "Haight/Noriega", None, 2.85),
            ("3", "2026-11-05T08:00:00", "Muni", "Judah", None, 2.85),
            ("4", "2026-11-06T08:00:00", "AC Transit", "6", None, 2.5),
            ("5", "2026-11-07T08:00:00", "BART", "Fruitvale", "16th St Mission", 4.4),
            ("6", "2026-11-08T08:00:00", "BART", "16th St Mission", "Fruitvale", 4.4),
        ],
    )
    client = _client(user)
    rides = client.get("/api/rides", params={"line": "7"}).json()["rides"]
    assert len(rides) == 2 and {r["route"] for r in rides} == {"7"}
    html = client.get("/partials/rides", params={"line": "Muni:N"}).text
    assert "N Judah" in html and 'name="line" value="Muni:N"' in html
    ac = client.get("/api/rides", params={"line": "AC Transit:6"}).json()["rides"]
    assert [r["route"] for r in ac] == ["6"]
    trip = client.get("/api/rides", params={"trip": "bart:FTVL|bart:16TH"}).json()
    assert len(trip["rides"]) == 2  # both directions
    page = client.get("/").text
    assert 'data-tab="routes"' in page
    assert "Muni lines" in page and "BART stations" in page
    assert (
        "Fruitvale ↔ 16th Street / Mission" in page or "16th Street ↔ Fruitvale" in page
    )


def test_old_cross_operator_ride_is_not_called_a_transfer(store):
    user = store.create_user("old@example.com")
    store.set_clipper_credentials(user.id, "old-clipper@example.com", "pw")
    store.discover_and_sync_cards(user.id, ["200"])
    _ingest(
        store,
        "200",
        [
            ("1", "2021-06-01T08:00:00", "Muni", "Mission", None, 2.5),
            ("2", "2021-06-01T08:20:00", "BART", "16th St Mission", "Fruitvale", 3.7),
        ],
    )
    html = _list(
        _client(user).get("/partials/rides", params={"period": "2021-06"}).text
    )
    assert (
        "Fruitvale" in html
        and "Xfer" not in html
        and "Free transfer" not in html
        and "Discounted transfer" not in html
    )


def test_filter_form(rider):
    client = _client(rider)
    html = client.get("/partials/rides").text
    assert 'class="ride-filters"' in html
    assert '<option value="BART"' in html
    assert "<option>2026</option>" in html
    assert '<option value="Fruitvale">' in html
    # The form sends year and month; they read like period.
    html = client.get(
        "/partials/rides", params={"year": "2026", "month": "11", "category": ""}
    ).text
    assert "November 2026" in html
    assert "<strong>3</strong> rides" in html
    assert '<option value="11" selected>' in html
    html = client.get("/partials/rides", params={"year": "2026"}).text
    assert "<strong>6</strong> rides" in html


def test_filtered_partial_totals_the_bar(rider):
    html = (
        _client(rider)
        .get("/partials/rides", params={"period": "2026-11", "category": "BART"})
        .text
    )
    assert "November 2026" in html
    assert "<strong>2</strong> rides" in html
    assert "$8.80" in html
    assert "Clear filters" in html


def test_load_more_returns_rows_only(rider):
    client = _client(rider)
    cursor = client.get("/api/rides", params={"limit": 1}).json()["next_cursor"]
    html = client.get("/partials/rides", params={"cursor": cursor}).text
    assert "<section" not in html
    assert "Caltrain" in html


def test_chart_data_names_its_periods(rider):
    data = _client(rider).get("/api/trips").json()
    # Data fetched Dec 6, so December isn't complete.
    assert data["periods"] == ["2026-11"]


def test_headline_compares_month_to_date(rider):
    html = _client(rider).get("/").text
    # Data fetched Dec 6, so through Dec 5: 3 rides against 2 by Nov 5.
    assert ">December</button>" in html
    assert "rides so far" in html
    assert ">1 vs. Nov</dd>" in html
    assert 'title="1 more than this point in November"' in html
    assert "Clipper rides through Dec 5" in html
    assert "updated-sources" not in html  # one source: nothing to list


def test_headline_uses_whole_months_once_the_data_moves_on(store):
    user = store.create_user("done@example.com")
    store.set_clipper_credentials(user.id, "clipper@example.com", "pw")
    store.discover_and_sync_cards(user.id, ["200"])
    _ingest(store, "200", RIDES[:3], fetched="2026-12-01 16:00:00")
    html = _client(user).get("/").text
    assert "November 2026" in html
    assert "so far" not in html
    assert "data-show-view" not in html  # one month: nothing to switch to
    assert "Clipper rides through Nov 30" in html


def test_the_top_switches_between_month_year_and_all_time(store):
    user = store.create_user("switch@example.com")
    store.set_clipper_credentials(user.id, "clipper@example.com", "pw")
    store.discover_and_sync_cards(user.id, ["400"])
    days = [
        "2025-01-10",
        "2025-12-04",
        "2025-12-20",  # after this point last year
        "2026-03-01",
        "2026-11-02",
        "2026-12-02",
        "2026-12-04",
    ]
    rides = [
        (str(n), f"{day}T09:00:00", "Muni", "Castro", None, 3.0)
        for n, day in enumerate(days)
    ]
    _ingest(store, "400", rides, fetched="2026-12-06 16:00:00")
    page = BeautifulSoup(_client(user).get("/").text, "html.parser")
    buttons = page.select("[data-show-view]")
    assert [b.text for b in buttons] == ["December", "2026", "All time"]
    assert [b["aria-pressed"] for b in buttons] == ["true", "false", "false"]
    totals = {t["data-view"]: t for t in page.select(".totals")}
    assert [key for key, t in totals.items() if t.has_attr("hidden")] == ["year", "all"]
    said = {k: " ".join(t.get_text(" ").split()) for k, t in totals.items()}
    assert said["month"].startswith("2 rides so far")
    assert "4 rides so far" in said["year"]
    assert "2 vs. 2025" in said["year"]
    assert "$12 spent so far" in said["year"]
    assert "7 rides" in said["all"]
    assert "Since Jan 2025" in said["all"]


def test_headline_shows_transfer_savings(store):
    user = store.create_user("saver@example.com")
    store.set_clipper_credentials(user.id, "clipper@example.com", "pw")
    store.discover_and_sync_cards(user.id, ["300"])
    rides = [
        ("1", "2026-10-03T09:00:00", "Muni", "Castro", None, 3.0),
        ("2", "2026-11-03T08:00:00", "BART", "Fruitvale", "16th St Mission", 4.4),
        ("3", "2026-11-03T08:30:00", "Muni", "Mission", None, 0.0),
    ]
    _ingest(store, "300", rides, fetched="2026-12-01 16:00:00")
    html = _client(user).get("/").text
    assert "Transfer savings" in html
    assert '<span class="ledger-value is-ok" data-count="third">$3</span>' in html
    assert "<span>1 free</span></span>" in html
    assert "<span>0 reduced</span>" not in html
    assert "journey" not in html.lower().split("<section")[0]


def test_estimated_bike_fares_say_so(store):
    from clippertv.ingest.lyft_bike import parse_download_csv, store_download
    from tests.ingest.test_lyft_bike import DOWNLOAD

    user = store.create_user("bike@example.com")
    conn = store.client
    db = Database(lambda: conn)
    store_download(db, user.id, parse_download_csv(DOWNLOAD))
    rebuild(db)
    client = _client(user)
    html = _list(client.get("/partials/rides", params={"period": "2026-12"}).text)
    assert html.count(">Est.<") == 3  # no receipts, so every fare is a guess
    assert "Estimated fare" in html
    assert "~$" not in html
    assert "$" in html
    rides = client.get("/api/rides").json()["rides"]
    assert {r["fare_estimated"] for r in rides} == {True}
    # With a second card, rows still omit Lyft Bike's redundant card label.
    store.create_bank_card(user.id, "Visa")
    html = _list(client.get("/partials/rides", params={"period": "2026-12"}).text)
    assert "ride-card" not in html


def test_clipper_placeholder_9999_is_not_a_stop(store):
    user = store.create_user("ac@example.com")
    store.set_clipper_credentials(user.id, "ac-clipper@example.com", "pw")
    store.discover_and_sync_cards(user.id, ["301"])
    _ingest(
        store,
        "301",
        [
            ("1", "2026-11-03T08:00:00", "AC Transit", "9999", None, 2.5),
            ("2", "2026-11-03T09:00:00", "AC Transit", "6", None, 2.5),
        ],
    )
    html = _list(
        _client(user).get("/partials/rides", params={"period": "2026-11"}).text
    )
    assert "9999" not in html
    assert "<b>6</b>" in html


def test_card_name_hidden_when_redundant(store):
    from clippertv.derive.build import bike_account

    user = store.create_user("cards@example.com")
    store.set_clipper_credentials(user.id, "cards-clipper@example.com", "pw")
    bike_acct = bike_account(user.id)
    store.discover_and_sync_cards(user.id, ["501", bike_acct])
    _ingest(
        store,
        "501",
        [("1", "2026-11-03T08:00:00", "BART", "Fruitvale", "16th St Mission", 4.4)],
    )
    client = _client(user)
    # Single transit card + Lyft Bike account: no card name needed on transit rides.
    html = _list(client.get("/partials/rides", params={"period": "2026-11"}).text)
    assert "ride-card" not in html

    # With a second transit card, unfiltered shows ride-card; filtered hides it.
    store.discover_and_sync_cards(user.id, ["501", "502", bike_acct])
    html = _list(client.get("/partials/rides", params={"period": "2026-11"}).text)
    assert "ride-card" in html
    filtered = _list(
        client.get("/partials/rides", params={"period": "2026-11", "card": "501"}).text
    )
    assert "ride-card" not in filtered


def test_operator_and_station_filters(store):
    user = store.create_user("filters@example.com")
    store.set_clipper_credentials(user.id, "filters-clipper@example.com", "pw")
    store.discover_and_sync_cards(user.id, ["601"])
    _ingest(
        store,
        "601",
        [
            ("1", "2026-11-03T08:00:00", "BART", "Fruitvale", "16th St Mission", 4.4),
            ("2", "2026-11-03T09:00:00", "Muni", "Castro", None, 2.85),
        ],
    )
    client = _client(user)
    by_op = client.get("/api/rides", params={"operator": "Muni"}).json()["rides"]
    assert [r["operator"] for r in by_op] == ["Muni"]

    by_station = client.get("/api/rides", params={"station": "bart:FTVL"}).json()[
        "rides"
    ]
    assert [r["operator"] for r in by_station] == ["BART"]

    html = client.get("/partials/rides", params={"station": "bart:FTVL"}).text
    assert 'name="station" value="bart:FTVL"' in html
    body = _list(html)
    assert "Fruitvale" in body
    assert "Castro" not in body

    # Single-mode operator pre-selects Mode dropdown and omits hidden operator.
    bart_html = client.get("/partials/rides", params={"operator": "BART"}).text
    assert '<option value="BART" selected>' in bart_html
    assert 'name="operator"' not in bart_html

    # Changing Mode dropdown overrides a stale hidden operator param.
    switched = client.get(
        "/api/rides", params={"category": "Muni Metro", "operator": "BART"}
    ).json()["rides"]
    assert [r["operator"] for r in switched] == ["Muni"]
