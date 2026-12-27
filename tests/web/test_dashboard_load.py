"""The dashboard loads in one request, and tells an open page about new data."""

import json
import re

import libsql
import pytest
from bs4 import BeautifulSoup
from fastapi.testclient import TestClient

from clippertv.auth.crypto import CredentialEncryption
from clippertv.data.db import Database
from clippertv.data.migrate import migrate
from clippertv.data.queries import QueryLayer
from clippertv.data.user_store import UserStore
from clippertv.derive.rebuild import rebuild
from clippertv.ingest.lyft_bike import read_download_bytes, store_download
from clippertv.web import auth as web_auth
from clippertv.web.cf_access import HEADER_NAME, AccessVerifier
from clippertv.web.deps import get_queries, get_user_store
from clippertv.web.main import app
from clippertv.web.templating import STATIC_DIR, static_url
from tests.ingest.test_lyft_bike import DOWNLOAD


class CountingDatabase(Database):
    """A Database that counts its statements (each is a round trip to Turso)."""

    def __init__(self, conn) -> None:
        super().__init__(lambda: conn)
        self.count = 0

    def execute(self, sql, params=()):
        self.count += 1
        return super().execute(sql, params)


@pytest.fixture
def env(monkeypatch):
    conn = libsql.connect(":memory:")
    migrate(conn)
    store = UserStore(
        client=conn, crypto=CredentialEncryption(CredentialEncryption.generate_key())
    )
    db = CountingDatabase(conn)
    app.dependency_overrides[get_user_store] = lambda: store
    app.dependency_overrides[get_queries] = lambda: QueryLayer(db)
    monkeypatch.setattr(web_auth.EnvConfig, "CF_ACCESS_TEAM_DOMAIN", "t.example")
    monkeypatch.setattr(web_auth.EnvConfig, "CF_ACCESS_AUD", "aud")
    monkeypatch.setattr(AccessVerifier, "email_from_token", lambda _self, t: t)
    yield store, conn, db
    app.dependency_overrides.clear()


def _client(user) -> TestClient:
    return TestClient(
        app, headers={HEADER_NAME: user.email, "Sec-Fetch-Site": "same-origin"}
    )


def _ride(conn, trip_id: str, when: str, fare: float = 3.0) -> None:
    conn.execute(
        "INSERT INTO raw_csv (trip_id, account_number, start_datetime,"
        " start_location, fare, operator, last_seen)"
        " VALUES (?, '900', ?, 'Castro', ?, 'Muni', '2026-12-19 10:00:00')",
        [trip_id, when, fare],
    )
    conn.commit()
    rebuild(Database(lambda: conn))


@pytest.fixture
def rider(env):
    store, conn, _db = env
    user = store.create_user("a@example.com")
    store.set_clipper_credentials(user.id, "c@example.com", "pw")
    store.discover_and_sync_cards(user.id, ["900"])
    _ride(conn, "t1", "2026-11-03T08:00:00")
    _ride(conn, "t2", "2026-12-02T08:00:00")
    return user


def test_page_carries_charts_rides_and_tables(env, rider):
    _store, _conn, db = env
    db.count = 0
    page = _client(rider).get("/").text

    charts = json.loads(
        re.search(r'id="chart-data">(.*?)</script>', page, re.S).group(1)
    )
    assert set(charts) == {"trips", "costs"}
    assert charts["trips"]["periods"] == ["2026-11"]  # December isn't over
    assert 'id="rides"' in page and "Recent rides" in page
    assert "Castro" in page
    assert 'id="annual"' in page and 'id="monthly"' in page
    # Nothing left for the browser to fetch before the page is complete.
    assert 'hx-trigger="load"' not in page
    # Dashboard reads are batched: each statement is a round trip (the eighth
    # is the Muni lines tab, the ninth the days ridden, for the streak).
    assert db.count <= 9


def test_freshness_reports_a_new_banner(env, rider):
    store, _conn, _db = env
    client = _client(rider)
    before = client.get("/api/freshness").json()["banners"]
    page = client.get("/").text
    assert f'data-banners="{before}"' in page and "wants to race" not in page

    friend = store.create_user("friend@example.com")
    store.invite_to_compare(friend, rider.email)
    after = client.get("/api/freshness").json()["banners"]
    assert after != before
    page = client.get("/").text
    assert f'data-banners="{after}"' in page and "wants to race you!" in page


def test_every_part_updated_in_place_is_on_the_page(env, rider):
    # dashboard.js swaps these selectors by name when new rides land: a renamed
    # class would quietly stop updating.
    _store, conn, _db = env
    conn.execute(
        "INSERT INTO raw_csv (trip_id, account_number, start_datetime,"
        " start_location, fare, operator, last_seen) VALUES"
        " ('r1', '900', '2026-12-04T08:00:00', '51B', 2.5, 'AC Transit',"
        " '2026-12-19 10:00:00')"
    )  # a known line, for the Routes tab
    conn.commit()
    rebuild(Database(lambda: conn))
    script = (STATIC_DIR / "dashboard.js").read_text()
    listed = re.search(r"const LIVE_PARTS = \[(.*?)\];", script, re.S).group(1)
    parts = set(re.findall(r"'([^']+)'", listed))
    page = BeautifulSoup(_client(rider).get("/").text, "html.parser")
    missing = {part for part in parts if len(page.select(part)) != 1}
    # Only without rides, and only in a filtered rides panel.
    assert missing == {".empty-state", "#rides .rides-total", "#rides .ride-passes"}


def test_headline_says_rides_for_a_lyft_bike_only_rider(env, rider):
    store, conn, _db = env
    assert "’s <em>transit</em>" in _client(rider).get("/").text

    biker = store.create_user("b@example.com")
    db = Database(lambda: conn)
    store_download(db, biker.id, read_download_bytes(DOWNLOAD.encode()))
    rebuild(db)
    page = _client(biker).get("/").text
    assert "’s <em>rides</em>" in page


def _headline(page: str) -> list[str]:
    totals = re.search(r'<dl class="totals" [^>]*>(.*?)</dl>', page, re.S).group(1)
    text = re.sub(
        r"<[^>]+>", " ", re.sub(r"<dd class=.*?</dd>", " ", totals, flags=re.S)
    )
    return text.split()


def test_totals_leave_out_lyft_bike_beside_transit(env, rider):
    store, conn, _db = env
    before = _headline(_client(rider).get("/").text)
    db = Database(lambda: conn)
    store_download(db, rider.id, read_download_bytes(DOWNLOAD.encode()))
    rebuild(db)
    # A bike ride in a month without transit doesn't become "this month".
    conn.execute(
        "INSERT INTO monthly_totals VALUES (?, '2027-01', 'Lyft Bike', 1, 1, 4, 0, 0)",
        [f"lyftbike:{rider.id}"],
    )
    conn.commit()

    page = _client(rider).get("/").text
    assert "’s <em>transit</em>" in page
    # Still December, with the same rides and spending as without the bikes.
    assert ">December</button>" in page
    assert _headline(page) == before
    # The bikes have a box of their own.
    assert "<span>Lyft Bike</span>" in page
    assert "<span>Transfer savings</span>" not in page


def test_lyft_bike_only_rider_has_their_rides_in_the_totals(env):
    store, conn, _db = env
    biker = store.create_user("b@example.com")
    db = Database(lambda: conn)
    store_download(db, biker.id, read_download_bytes(DOWNLOAD.encode()))
    rebuild(db)
    page = _client(biker).get("/").text
    assert int(_headline(page)[0]) > 0
    assert "<span>Lyft Bike</span>" not in page


def test_freshness_moves_when_new_rides_land(env, rider):
    _store, conn, _db = env
    client = _client(rider)
    before = client.get("/api/freshness").json()
    assert before["pending"] is False
    page = client.get("/").text
    assert f'data-version="{before["version"]}"' in page

    _ride(conn, "t3", "2026-12-03T08:00:00")
    assert client.get("/api/freshness").json()["version"] != before["version"]


def test_freshness_is_pending_until_an_upload_is_rebuilt(env, rider):
    _store, conn, _db = env
    conn.execute(
        "UPDATE clipper_cards SET kind = 'bank', uploaded_at = '2999-01-01 00:00:00'"
    )
    conn.commit()
    client = _client(rider)
    assert client.get("/api/freshness").json()["pending"] is True
    assert 'data-pending="1"' in client.get("/").text

    conn.execute("UPDATE clipper_cards SET uploaded_at = '2000-01-01 00:00:00'")
    conn.commit()
    assert client.get("/api/freshness").json()["pending"] is False


def test_static_files_are_cached():
    client = TestClient(app)
    versioned = client.get(static_url("dashboard.js"))
    assert versioned.headers["cache-control"] == "public, max-age=31536000, immutable"
    font = client.get("/static/dm-sans-latin-wght-normal.woff2")
    assert font.headers["cache-control"] == "public, max-age=86400"


def test_scripts_are_served_from_the_app(env, rider):
    page = _client(rider).get("/").text
    assert "unpkg.com" not in page and "jsdelivr" not in page
    assert static_url("vendor/chart-4.4.1.umd.min.js") in page


def test_repeat_loads_reuse_reads_until_a_rebuild(env, rider):
    _store, conn, db = env
    ql = QueryLayer(db)
    app.dependency_overrides[get_queries] = lambda: ql
    client = _client(rider)

    db.count = 0
    first = client.get("/").text
    reads = db.count
    assert reads > 1

    db.count = 0
    assert client.get("/").text == first
    assert db.count == 1  # only freshness: everything else is remembered

    _ride(conn, "t3", "2026-12-03T08:00:00")
    db.count = 0
    again = client.get("/").text
    assert db.count == reads
    assert again != first


def test_long_tables_open_with_a_few_rows(env, rider):
    _store, conn, _db = env
    for month in range(1, 11):
        _ride(conn, f"m{month}", f"2026-{month:02}-05T08:00:00")
    client = _client(rider)
    page = BeautifulSoup(client.get("/").text, "html.parser")

    for table_id in ("monthly-trips", "monthly-costs"):
        table = page.select_one(f"#{table_id}")
        assert table.has_attr("data-partial")
        rows = table.select("tbody tr")
        assert len(rows) == 8
        assert page.select_one(f'[data-show-more="{table_id}"]')

        # The rest, for "Load more": the same rows, then the others hidden.
        whole = BeautifulSoup(
            client.get(f"/partials/table/{table_id}").text, "html.parser"
        ).select_one(f"#{table_id}")
        assert not whole.has_attr("data-partial")
        assert whole.thead == table.thead
        every = whole.select("tbody tr")
        assert len(every) == 12
        assert every[:8] == rows
        assert all(r["class"] == ["row-more"] for r in every[8:])
    # One year fits, so there is nothing to load.
    assert not page.select_one('[data-show-more="yearly-trips"]')
    assert not page.select_one("#yearly-trips").has_attr("data-partial")


def test_the_routes_table_opens_with_a_few_rows(env, rider):
    _store, conn, _db = env
    for i, line in enumerate(
        ["6", "12", "18", "22", "33", "36", "51A", "51B", "52", "72"]
    ):
        conn.execute(
            "INSERT INTO raw_csv (trip_id, account_number, start_datetime,"
            " start_location, fare, operator, last_seen) VALUES"
            " (?, '900', ?, ?, 2.5, 'AC Transit', '2026-12-19 10:00:00')",
            [f"r{i}", f"2026-10-{i + 1:02}T08:00:00", line],
        )
    conn.commit()
    rebuild(Database(lambda: conn))
    client = _client(rider)
    page = BeautifulSoup(client.get("/").text, "html.parser")
    rows = page.select("#routes-table tbody tr")
    assert len(rows) == 8

    whole = client.get("/partials/table/routes-table")
    every = BeautifulSoup(whole.text, "html.parser").select("tbody tr")
    assert len(every) == 10
    assert every[:8] == rows
    # "New in 2026" counts routes past the first few too.
    assert len([r for r in every if r.has_attr("data-new")]) == 10


def test_whole_tables_are_only_for_real_tables_and_riders(env, rider):
    store, _conn, _db = env
    assert _client(rider).get("/partials/table/users").status_code == 404
    newcomer = store.create_user("new@example.com")
    assert _client(newcomer).get("/partials/table/monthly-trips").status_code == 404
