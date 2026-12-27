"""Uploading a bank card's trip history in Settings, and the monthly nudge."""

from datetime import UTC, datetime
from unittest.mock import patch

import libsql
import pytest
from fastapi.testclient import TestClient

from clippertv.auth.crypto import CredentialEncryption
from clippertv.data.db import Database
from clippertv.data.migrate import migrate
from clippertv.data.queries import QueryLayer
from clippertv.data.user_store import UserStore
from clippertv.derive.rebuild import rebuild
from clippertv.ingest.bankcard import BankStoreResult
from clippertv.web import auth as web_auth
from clippertv.web.cf_access import HEADER_NAME, AccessVerifier
from clippertv.web.deps import get_db, get_queries, get_user_store
from clippertv.web.main import app
from clippertv.web.settings_routes import _upload_message

CSV = (
    '"END DATE/TIME","FARE","OPERATOR","START DATE/TIME","TRIP ID"\n'
    '"N/A","$2.85","Muni","12/12/2026 23:14:28","200000003"\n'
    '"12/12/2026 17:42:40","$5.10","WETA","12/12/2026 17:12:38","200000002"\n'
)


@pytest.fixture
def env(monkeypatch):
    conn = libsql.connect(":memory:")
    migrate(conn)
    store = UserStore(
        client=conn, crypto=CredentialEncryption(CredentialEncryption.generate_key())
    )
    db = Database(lambda: conn)
    app.dependency_overrides[get_user_store] = lambda: store
    app.dependency_overrides[get_queries] = lambda: QueryLayer(conn)
    app.dependency_overrides[get_db] = lambda: db
    monkeypatch.setattr(web_auth.EnvConfig, "CF_ACCESS_TEAM_DOMAIN", "t.example")
    monkeypatch.setattr(web_auth.EnvConfig, "CF_ACCESS_AUD", "aud")
    monkeypatch.setattr(AccessVerifier, "email_from_token", lambda _self, t: t)
    yield store, db
    app.dependency_overrides.clear()


def _client(user) -> TestClient:
    return TestClient(
        app, headers={HEADER_NAME: user.email, "Sec-Fetch-Site": "same-origin"}
    )


def _upload(client, text=CSV, **form):
    return client.post(
        "/settings/bank-cards/upload",
        files={"file": ("Bankcard-trip-history.csv", text.encode(), "text/csv")},
        data=form,
    )


@patch("clippertv.web.settings_routes.request_rebuild")
def test_uploading_to_a_new_card_stores_its_rides(rebuild_soon, env):
    store, db = env
    user = store.create_user("a@example.com")
    client = _client(user)

    r = _upload(client, card_id="new", new_card_name="Visa 1234")
    assert r.status_code == 200
    assert "Added 2 rides to Visa 1234." in r.text
    assert '<a href="/">Your dashboard</a> will update in a minute' in r.text
    rebuild_soon.assert_called_once()
    (card,) = store.get_user_clipper_cards(user.id)
    assert (card.kind, card.card_name) == ("bank", "Visa 1234")

    # The same file again adds nothing and needs no rebuild.
    r = _upload(client, card_id=card.id)
    assert "Nothing new. All 2 rides were already here." in r.text
    assert "in a minute" not in r.text
    assert rebuild_soon.call_count == 1

    # After the rebuild the rides are the user's, on the dashboard.
    rebuild(db)
    r = client.get("/")
    assert r.status_code == 200
    assert "bank card rides for" not in r.text


@pytest.mark.parametrize(
    ("stored", "said"),
    [
        (BankStoreResult(seen=1, new=1), "Added 1 ride to Visa."),
        (
            BankStoreResult(seen=5, new=3),
            "Added 3 rides to Visa. The other 2 were already here.",
        ),
        (BankStoreResult(seen=1), "Nothing new. That ride was already here."),
        (
            BankStoreResult(seen=4, new=1, moved=1, on_clipper_card=1),
            "Added 1 ride to Visa. Moved 1 ride to Visa from another of your bank"
            " cards. Left out 1 ride already on your Clipper card."
            " The other one was already here.",
        ),
        (BankStoreResult(), "That file has no rides. Saved as Visa's latest upload."),
    ],
)
def test_an_upload_says_what_it_did(stored, said):
    assert _upload_message("Visa", stored) == said


@patch("clippertv.web.settings_routes.request_rebuild")
def test_a_clipper_card_csv_is_explained_not_stored(_rebuild, env):
    store, _db = env
    user = store.create_user("a@example.com")
    r = _upload(
        _client(user),
        text="TRIP ID,ACCOUNT NUMBER,START DATE/TIME\n1,100,01/01/2026 08:00:00\n",
    )
    assert "banner-error" in r.text
    assert "imports it every morning" in r.text
    assert store.get_user_clipper_cards(user.id) == []


@patch("clippertv.web.settings_routes.request_rebuild")
def test_cannot_upload_to_someone_elses_card(_rebuild, env):
    store, _db = env
    alice = store.create_user("alice@example.com")
    bob = store.create_user("bob@example.com")
    card = store.create_bank_card(alice.id, "Visa")
    assert _upload(_client(bob), card_id=card.id).status_code == 404


def test_the_dashboard_nudges_when_a_bank_card_is_due(env):
    store, _db = env
    user = store.create_user("a@example.com")
    store.create_bank_card(user.id, "Amex")  # never uploaded
    # No Clipper account connected: the bank card alone opens the dashboard.
    r = _client(user).get("/", follow_redirects=False)
    assert r.status_code == 200
    assert "bank card rides for Amex!" in r.text


def test_settings_explains_where_to_get_the_file(env):
    store, _db = env
    user = store.create_user("a@example.com")
    r = _client(user).get("/settings")
    assert "clippercard.com/bankcardtriphistory" in r.text
    # With no bank card yet, "A new card" is the only choice: its name shows.
    assert 'id="new-card-field">' in r.text


def test_an_old_bank_upload_does_not_hold_back_the_date(env):
    store, db = env
    user = store.create_user("a@example.com")
    store.discover_and_sync_cards(user.id, ["100"])
    card = store.create_bank_card(user.id, "Visa")
    for n, start in enumerate(["2026-12-05 09:00:00", "2026-12-20 11:05:00"]):
        db.execute(
            "INSERT INTO raw_csv (trip_id, account_number, start_datetime,"
            " fare, operator, last_seen) VALUES (?, '100', ?, 2.85, 'Muni', ?)",
            [f"t{n}", start, "2026-12-21 13:01:00"],
        )
    db.execute(
        "UPDATE clipper_cards SET uploaded_at = '2026-12-19 20:53:00' WHERE id = ?",
        [card.id],
    )
    db.conn.commit()
    store.record_fetch_success(user.id, datetime(2026, 12, 21, 13, 1, tzinfo=UTC))
    rebuild(db)

    ql = QueryLayer(db.conn)
    accounts = ["100", card.account_number]
    assert ql.data_as_of(accounts) == datetime(2026, 12, 21, 13, 1)
    # A bank-card-only rider is as fresh as their last upload.
    assert ql.data_as_of([card.account_number]) == datetime(2026, 12, 19, 20, 53)

    html = _client(user).get("/").text
    assert "Clipper rides through Dec 20" in html
    # The ride after the upload counts in the headline.
    assert '<b data-count="rides">2</b> rides so far' in html


def test_each_source_has_its_own_date(env):
    """An old bank upload is compared, dated and labelled on its own."""
    store, db = env
    user = store.create_user("a@example.com")
    store.discover_and_sync_cards(user.id, ["100"])
    card = store.create_bank_card(user.id, "Visa")

    def clipper(day):
        db.execute(
            "INSERT INTO raw_csv (trip_id, account_number, start_datetime,"
            " fare, operator, last_seen) VALUES (?, '100', ?, 2.85, 'Muni', ?)",
            [f"c{day}", f"{day} 09:00:00", "2026-12-21 13:01:00"],
        )

    for day in ("2026-11-20", "2026-11-25", "2026-12-05", "2026-12-20"):
        clipper(day)
    rows = ["11/05/2026", "11/15/2026", "12/02/2026"]
    csv = '"END DATE/TIME","FARE","OPERATOR","START DATE/TIME","TRIP ID"\n' + "".join(
        f'"N/A","$2.85","Muni","{day} 08:00:00","30000000{n}"\n'
        for n, day in enumerate(rows)
    )
    with patch("clippertv.web.settings_routes.request_rebuild"):
        assert _upload(_client(user), csv, card_id=card.id).status_code == 200
    db.execute(
        "UPDATE clipper_cards SET uploaded_at = '2026-12-10 20:00:00' WHERE id = ?",
        [card.id],
    )
    db.conn.commit()
    store.record_fetch_success(user.id, datetime(2026, 12, 21, 13, 1, tzinfo=UTC))
    rebuild(db)

    html = _client(user).get("/").text
    # December: 2 Clipper and 1 Visa. November: Clipper to the 20th (1), Visa
    # to the 10th (1), not its ride on the 15th.
    assert '<b data-count="rides">3</b> rides so far' in html
    assert ">1 vs. Nov</dd>" in html
    assert "<dt>Clipper card</dt><dd>Through Dec 20</dd>" in html
    assert "<dt>Visa</dt><dd>Updated Dec 10</dd>" in html


def test_a_bank_card_only_rider_is_pointed_to_uploads(env):
    store, _db = env
    user = store.create_user("a@example.com")
    store.create_bank_card(user.id, "Visa")
    r = _client(user).get("/", follow_redirects=False)
    assert r.status_code == 200
    assert "Rides you upload or forward show up here" in r.text


def test_the_welcome_page_points_bank_card_riders_to_settings(env):
    store, _db = env
    user = store.create_user("a@example.com")
    r = _client(user).get("/")
    assert 'href="/settings#bank-cards"' in r.text


def test_settings_lists_each_card_under_its_own_source(env):
    store, _ = env
    user = store.create_user("a@example.com")
    store.discover_and_sync_cards(user.id, ["100000000002"])
    store.create_bank_card(user.id, "Visa 1234")

    html = _client(user).get("/settings").text
    clipper, bank = html.split('id="bank-cards"')
    assert "100000000002" in clipper and "Visa 1234" not in clipper
    assert "Visa 1234" in bank and "100000000002" not in bank
    assert html.count('value="Visa 1234"') == 1


def test_settings_has_the_anchors_other_pages_link_to(env):
    store, _ = env
    html = _client(store.create_user("a@example.com")).get("/settings").text
    for anchor in ("clipper-account", "bank-cards", "compare"):
        assert f'id="{anchor}"' in html
    # Nothing connected yet, so the Clipper row starts open.
    assert '<details class="fold" id="clipper-account" open>' in html
