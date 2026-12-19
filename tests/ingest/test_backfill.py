"""Tests for the one-time statement backfill (made-up rows, not real data)."""

import libsql
import pytest

from clippertv.data.db import Database
from clippertv.data.migrate import migrate
from clippertv.ingest.backfill import (
    StatementRow,
    _statement_ts,
    load_monthly,
    load_statement,
    read_monthly_csv,
    read_statement_csv,
    write_statement_csv,
)

ACCOUNT = "100000000002"


@pytest.fixture
def db() -> Database:
    database = Database(lambda: libsql.connect(":memory:"))
    migrate(database.conn)
    return database


def _row(**kw) -> StatementRow:
    base = dict(
        card_serial="1200000001",
        ts="2024-03-01T08:00:00",
        txn_datetime="Mar 01, 2024 08:00:00 AM",
        txn_type="Single Journey",
        participant="SF Muni",
        product="Clipper Cash",
        location="SFM bus",
        route="38R",
        txn_value="$2.50",
        remaining_value="$17.50",
        source_file="card.pdf",
    )
    base.update(kw)
    return StatementRow(**base)


def test_statement_date_survives_a_wrapped_line():
    assert _statement_ts("Nov 05, 2021 05: 10:44 PM") == "2021-11-05T17:10:44"
    assert _statement_ts("not a date") is None


def test_statement_csv_round_trip(tmp_path):
    rows = [_row(), _row(txn_type="Entry Tag", participant="Caltrain")]
    path = tmp_path / "rows.csv"
    write_statement_csv(rows, path)
    assert read_statement_csv(path) == rows


def test_statement_load_skips_rows_already_stored(db):
    first = [
        _row(),
        _row(ts="2024-03-01T09:00:00", txn_datetime="Mar 01, 2024 09:00:00 AM"),
    ]
    assert load_statement(db, first, ACCOUNT) == 2
    # An overlapping second file prints the second row again.
    again = [
        first[1],
        _row(ts="2024-03-02T09:00:00", txn_datetime="Mar 02, 2024 09:00:00 AM"),
    ]
    assert load_statement(db, again, ACCOUNT) == 1
    stored = db.execute("SELECT COUNT(*) FROM raw_statement").fetchone()[0]
    assert stored == 3


MONTHLY = """Transaction Date,Transaction Type,Location,Route,Product,Debit,Credit,Balance,Category
2025-06-27 21:22:00,Single-tag fare payment,SFM bus,43,Clipper Cash,2.75,,19.0,Muni Bus
2025-06-20 00:00:00,Manual entry,,,,,,,Caltrain Entrance
not a date,Single-tag fare payment,SFM bus,43,Clipper Cash,2.75,,16.25,Muni Bus
"""


def test_monthly_keeps_category_only_on_manual_rows(tmp_path):
    path = tmp_path / "data_x.csv"
    path.write_text(MONTHLY)
    rows = read_monthly_csv(path)
    assert [(r.txn_type, r.manual_category) for r in rows] == [
        ("Single-tag fare payment", None),
        ("Manual entry", "Caltrain Entrance"),
    ]
    assert rows[0].route == "43"
    assert rows[0].debit == "2.75"


def test_monthly_load_is_idempotent(db, tmp_path):
    path = tmp_path / "data_x.csv"
    path.write_text(MONTHLY)
    rows = read_monthly_csv(path)
    assert load_monthly(db, rows, ACCOUNT) == 2
    assert load_monthly(db, rows, ACCOUNT) == 0
