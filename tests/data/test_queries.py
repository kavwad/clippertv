"""Tests for the dashboard query layer (reads monthly_totals and boardings)."""

import sqlite3

import pytest

from clippertv.data.domain import AggregateBucket
from clippertv.data.migrate import migrate
from clippertv.data.queries import QueryLayer, to_yearly


@pytest.fixture
def ql():
    conn = sqlite3.connect(":memory:")
    migrate(conn)
    totals = [
        # account, period, category, boardings, journeys, fares, passes, adj
        ("A", "2026-02", "BART", 2, 2, 9.10, 0.0, 0.0),
        ("A", "2026-03", "BART", 1, 1, 4.55, 0.0, 0.0),
        ("A", "2026-03", "Muni Metro", 2, 1, 2.85, 0.0, 0.0),
        ("A", "2026-03", "Caltrain", 0, 0, 0.0, 184.80, 0.0),
        ("B", "2026-03", "Muni Bus", 3, 2, 5.70, 0.0, 2.85),
    ]
    conn.executemany("INSERT INTO monthly_totals VALUES (?,?,?,?,?,?,?,?)", totals)
    conn.execute(
        "INSERT INTO boardings (account_number, ts, operator, mode, fare, source,"
        " source_ref, journey) VALUES ('A', '2026-03-14T09:00:00', 'BART', 'BART',"
        " 4.55, 'csv', 'csv:1', 1)"
    )
    conn.commit()
    return QueryLayer(conn)


def test_monthly_by_category_sums_spend(ql):
    got = {(b.period, b.category): b for b in ql.monthly_by_category(["A", "B"])}
    assert got[("2026-02", "BART")] == AggregateBucket(
        "2026-02", "BART", 2, pytest.approx(9.10), 2
    )
    # A pass with no rides that month still counts as spend.
    assert got[("2026-03", "Caltrain")].total_fare == pytest.approx(184.80)
    assert got[("2026-03", "Muni Bus")].total_fare == pytest.approx(8.55)


def test_monthly_by_category_is_scoped_to_accounts(ql):
    assert {b.category for b in ql.monthly_by_category(["B"])} == {"Muni Bus"}
    assert ql.monthly_by_category([]) == []


def test_to_yearly(ql):
    [bart] = [
        b for b in to_yearly(ql.monthly_by_category(["A"])) if b.category == "BART"
    ]
    assert (bart.period, bart.count, bart.journeys) == ("2026", 3, 3)
    assert bart.total_fare == pytest.approx(13.65)


def test_monthly_trip_counts(ql):
    assert ql.monthly_trip_counts(["A"]) == [("2026-02", 2), ("2026-03", 3)]


def test_most_recent_date(ql):
    assert ql.most_recent_date(["A"]) == "2026-03-14"
    assert ql.most_recent_date(["B"]) is None
