"""Bank-card trip history: parsing an upload and storing it per bank card."""

from datetime import datetime

import libsql
import pytest

from clippertv.auth.crypto import CredentialEncryption
from clippertv.data.db import Database
from clippertv.data.migrate import migrate
from clippertv.data.models import ClipperCard
from clippertv.data.user_store import UserStore
from clippertv.ingest.bankcard import (
    NotBankCardCsv,
    due_for_upload,
    parse_bankcard_csv,
    store_bank_rides,
)

HEADER = '"END DATE/TIME","FARE","OPERATOR","START DATE/TIME","TRIP ID"\n'
SAMPLE = HEADER + (
    '"N/A","$0.00","Muni","12/12/2026 23:25:54","200000004"\n'
    '"N/A","$2.85","Muni","12/12/2026 23:14:28","200000003"\n'
    '"12/12/2026 17:42:40","$5.10","WETA","12/12/2026 17:12:38","200000002"\n'
    '"N/A","$2.85","Muni","10/19/2026 19:14:20","200000001"\n'
)


def test_parses_rows_as_delivered():
    rides = parse_bankcard_csv("\ufeff" + SAMPLE)
    assert [r.trip_id for r in rides] == [
        "200000004",
        "200000003",
        "200000002",
        "200000001",
    ]
    ferry = rides[2]
    assert ferry.operator == "WETA"
    assert ferry.fare == 5.10
    assert ferry.start_datetime == datetime(2026, 12, 12, 17, 12, 38)
    assert ferry.end_datetime == datetime(2026, 12, 12, 17, 42, 40)
    assert rides[0].end_datetime is None  # "N/A"
    assert rides[0].fare == 0.0


def test_an_empty_history_has_no_rides():
    assert parse_bankcard_csv(HEADER) == []


def test_the_clipper_card_csv_is_turned_away():
    card_csv = (
        "TRIP ID,ACCOUNT NUMBER,START DATE/TIME,END DATE/TIME,START LOCATION,"
        "END LOCATION,FARE,OPERATOR,PASS\n"
    )
    with pytest.raises(NotBankCardCsv, match="imports it every morning"):
        parse_bankcard_csv(card_csv)


def test_other_files_are_turned_away():
    with pytest.raises(NotBankCardCsv, match="doesn't look like"):
        parse_bankcard_csv("date,amount\n2026-01-01,4.00\n")


@pytest.fixture
def env():
    conn = libsql.connect(":memory:")
    migrate(conn)
    store = UserStore(
        client=conn, crypto=CredentialEncryption(CredentialEncryption.generate_key())
    )
    return store, Database(lambda: conn)


def _count(db: Database, account: str) -> int:
    return db.execute(
        "SELECT COUNT(*) FROM raw_bankcard WHERE account_number = ?", [account]
    ).fetchone()[0]


def test_reuploading_overlapping_ranges_adds_only_new_rides(env):
    store, db = env
    user = store.create_user("a@example.com")
    card = store.create_bank_card(user.id, "Visa 1234")
    rides = parse_bankcard_csv(SAMPLE)

    first = store_bank_rides(db, user.id, card.account_number, rides[2:])
    assert (first.new, first.seen) == (2, 2)

    again = store_bank_rides(db, user.id, card.account_number, rides)
    assert (again.new, again.updated, again.on_clipper_card, again.seen) == (2, 0, 0, 4)
    assert again.first == datetime(2026, 10, 19, 19, 14, 20)
    assert again.last == datetime(2026, 12, 12, 23, 25, 54)
    assert _count(db, card.account_number) == 4
    assert store.get_clipper_card(card.id).uploaded_at is not None


def test_a_corrected_fare_updates_the_row(env):
    store, db = env
    user = store.create_user("a@example.com")
    card = store.create_bank_card(user.id, "Visa")
    store_bank_rides(db, user.id, card.account_number, parse_bankcard_csv(SAMPLE))
    fixed = parse_bankcard_csv(
        SAMPLE.replace('"$2.85","Muni","10/19', '"$2.50","Muni","10/19')
    )

    result = store_bank_rides(db, user.id, card.account_number, fixed)
    assert (result.new, result.updated) == (0, 1)
    fare = db.execute(
        "SELECT fare FROM raw_bankcard WHERE trip_id = '200000001'"
    ).fetchone()[0]
    assert fare == 2.50


def test_rides_move_to_the_card_the_rider_picks_next(env):
    store, db = env
    user = store.create_user("a@example.com")
    wrong = store.create_bank_card(user.id, "Visa")
    right = store.create_bank_card(user.id, "Amex")
    rides = parse_bankcard_csv(SAMPLE)
    store_bank_rides(db, user.id, wrong.account_number, rides)

    result = store_bank_rides(db, user.id, right.account_number, rides)
    assert (result.new, result.moved) == (0, 4)
    assert _count(db, wrong.account_number) == 0
    assert _count(db, right.account_number) == 4


def test_another_riders_upload_never_touches_your_trips(env):
    store, db = env
    alice = store.create_user("alice@example.com")
    mallory = store.create_user("mallory@example.com")
    a_card = store.create_bank_card(alice.id, "Visa")
    m_card = store.create_bank_card(mallory.id, "Visa")
    rides = parse_bankcard_csv(SAMPLE)
    # Mallory uploads Alice's trip IDs first, to squat on them.
    store_bank_rides(db, mallory.id, m_card.account_number, rides)

    result = store_bank_rides(db, alice.id, a_card.account_number, rides)
    assert (result.new, result.moved) == (4, 0)
    assert _count(db, a_card.account_number) == 4
    assert _count(db, m_card.account_number) == 4
    assert store.bank_card_rides(alice.id)[a_card.account_number][2] == 4


def test_trips_already_on_your_clipper_card_are_left_out(env):
    store, db = env
    user = store.create_user("a@example.com")
    other = store.create_user("b@example.com")
    store.discover_and_sync_cards(user.id, ["100000000001"])
    store.discover_and_sync_cards(other.id, ["100000000009"])
    card = store.create_bank_card(user.id, "Visa")
    db.execute(
        "INSERT INTO raw_csv (trip_id, account_number) VALUES"
        " ('200000001', '100000000001'), ('200000002', '100000000009')"
    )
    db.conn.commit()

    result = store_bank_rides(
        db, user.id, card.account_number, parse_bankcard_csv(SAMPLE)
    )
    # Someone else's Clipper trip doesn't block (or reveal) anything.
    assert (result.new, result.on_clipper_card) == (3, 1)


def test_an_unreadable_start_time_rejects_the_file():
    bad = SAMPLE.replace("10/19/2026 19:14:20", "10/19/2026 7:14 PM")
    with pytest.raises(NotBankCardCsv, match="start time of trip 200000001"):
        parse_bankcard_csv(bad)


def test_an_empty_upload_still_counts_as_an_upload(env):
    store, db = env
    user = store.create_user("a@example.com")
    card = store.create_bank_card(user.id, "Visa")
    result = store_bank_rides(db, user.id, card.account_number, [])
    assert result.seen == 0
    assert store.get_clipper_card(card.id).uploaded_at is not None


def test_bank_cards_are_cards_with_a_made_up_account(env):
    store, _db = env
    user = store.create_user("a@example.com")
    card = store.create_bank_card(user.id, "Visa 1234")
    assert card.kind == "bank"
    assert card.account_number.startswith("bank-")
    # A Clipper card found later is still "Card 1".
    cards = store.discover_and_sync_cards(user.id, ["100000000001"])
    clipper = [c for c in cards if c.kind == "clipper"]
    assert [c.card_name for c in clipper] == ["Card 1"]


def _card(kind="bank", uploaded_at=None, hidden=False) -> ClipperCard:
    return ClipperCard(
        id="c",
        user_id="u",
        account_number="bank-x",
        card_name="Visa",
        kind=kind,
        uploaded_at=uploaded_at,
        hidden=hidden,
    )


def test_a_bank_card_is_due_once_a_new_month_starts():
    now = datetime(2026, 12, 19, 12, 0)
    assert due_for_upload([_card()], now)  # never uploaded
    assert not due_for_upload([_card(uploaded_at=datetime(2026, 12, 1, 0, 5))], now)
    assert due_for_upload([_card(uploaded_at=datetime(2026, 11, 30, 23, 0))], now)
    assert not due_for_upload([_card(hidden=True)], now)
    assert not due_for_upload([_card(kind="clipper")], now)


def test_deleting_an_account_removes_its_bank_card_rides(env):
    store, db = env
    user = store.create_user("a@example.com")
    card = store.create_bank_card(user.id, "Visa")
    store_bank_rides(db, user.id, card.account_number, parse_bankcard_csv(SAMPLE))

    store.delete_user(user)
    assert db.execute("SELECT COUNT(*) FROM raw_bankcard").fetchone()[0] == 0
