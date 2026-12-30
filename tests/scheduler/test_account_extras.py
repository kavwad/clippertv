"""The import also reads a rider's cards, their types and their orders."""

from datetime import UTC, date, datetime, timedelta
from unittest.mock import patch

import libsql
import pytest

from clippertv.auth.crypto import CredentialEncryption
from clippertv.data.db import Database
from clippertv.data.migrate import migrate
from clippertv.data.user_store import UserStore
from clippertv.ingest.clipper import ORDERS_START, AccountCard, ClipperUnavailable
from clippertv.scheduler.service import run_ingestion
from tests.ingest.test_clipper_account import HEADER, order_row

ACCOUNT = "100000000002"
SERVICE = "clippertv.scheduler.service"


@pytest.fixture
def env(monkeypatch):
    db = Database(lambda: libsql.connect(":memory:"))
    migrate(db.conn)
    store = UserStore(
        client=db, crypto=CredentialEncryption(CredentialEncryption.generate_key())
    )
    user = store.create_user("a@example.com")
    store.set_clipper_credentials(user.id, "c@example.com", "pw")

    def login(session, _email, _password):
        session.csrf_token = "t"
        session.cards = [AccountCard(ACCOUNT, "Work")]

    monkeypatch.setattr(f"{SERVICE}.login", login)
    monkeypatch.setattr(f"{SERVICE}._build_user_store", lambda: store)
    monkeypatch.setattr(f"{SERVICE}.iter_transactions", lambda *_a, **_k: [])
    monkeypatch.setattr(f"{SERVICE}.time.sleep", lambda _s: None)
    monkeypatch.setattr("clippertv.data.db.get_database", lambda: db)
    return db, store, user


@patch(f"{SERVICE}.fetch_card_type", return_value="Senior")
@patch(f"{SERVICE}.iter_orders", return_value=[HEADER + order_row()])
def test_an_import_with_no_rides_still_reads_the_account(orders, card_type, env):
    db, store, user = env
    [result] = run_ingestion(days=7)
    assert result.error is None
    assert result.first_sightings == ["order 'Caltrain Adult 1 Zone Monthly Pass'"]
    [card] = store.get_user_clipper_cards(user.id)
    assert (card.card_name, card.card_type) == ("Work", "Senior")
    assert db.execute("SELECT passes FROM monthly_totals").fetchall() == [(96.0,)]
    assert orders.call_args.args[1] == ORDERS_START.isoformat()

    # The next day: types are known, and orders are asked for a week back.
    [result] = run_ingestion(days=7)
    assert result.first_sightings == []
    card_type.assert_called_once()
    week = date.today() - timedelta(days=7)
    assert orders.call_args.args[1] == max(week, ORDERS_START).isoformat()

    run_ingestion(days=65)  # the weekly run reads types again
    assert card_type.call_count == 2

    store.delete_user(store.get_user_by_id(user.id))
    assert db.execute("SELECT COUNT(*) FROM raw_orders").fetchone()[0] == 0


@patch(f"{SERVICE}.fetch_card_type", return_value="Adult")
@patch(f"{SERVICE}.iter_orders")
def test_buying_a_named_card_is_no_first_sighting(orders, _card_type, env):
    orders.return_value = [HEADER + order_row(products="Cash Value; Work; ")]
    assert run_ingestion(days=7)[0].first_sightings == []


@patch(f"{SERVICE}.fetch_card_type", side_effect=ClipperUnavailable("500"))
@patch(f"{SERVICE}.iter_orders", side_effect=ClipperUnavailable("500"))
def test_failing_extras_never_fail_the_rides(_orders, _type, env):
    _db, store, user = env
    [result] = run_ingestion(days=7)
    assert result.error is None
    after = store.get_user_by_id(user.id)
    assert after.last_fetched_at is not None
    assert after.orders_fetched_at is None

    with patch(f"{SERVICE}.logs.error") as alarm:
        store.record_orders_fetched(user.id, datetime.now(UTC) - timedelta(days=2))
        run_ingestion(days=7)
        alarm.assert_not_called()
        store.record_orders_fetched(user.id, datetime.now(UTC) - timedelta(days=8))
        run_ingestion(days=7)
        alarm.assert_called_once()
