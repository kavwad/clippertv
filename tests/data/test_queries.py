"""Tests for the dashboard query layer (reads monthly_totals and boardings)."""

import sqlite3
from datetime import date, datetime

import pytest

from clippertv.data.domain import AggregateBucket
from clippertv.data.migrate import migrate
from clippertv.data.queries import QueryLayer, RideFilter, to_yearly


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


def test_monthly_rides_by_card(ql):
    assert ql.monthly_rides_by_card(["A", "C"]) == {"A": {"2026-02": 2, "2026-03": 3}}
    assert ql.monthly_rides_by_card([]) == {}


def test_most_recent_date(ql):
    assert ql.most_recent_date(["A"]) == "2026-03-14"
    assert ql.most_recent_date(["B"]) is None


@pytest.fixture
def rides_ql():
    """Two cards: a BART trip with a Muni transfer, a later ride, a pass."""
    conn = sqlite3.connect(":memory:")
    migrate(conn)
    rows = [
        # account, ts, mode, location, end_location, fare, journey, transfer
        ("A", "2026-03-02T08:00:00", "BART", "Fruitvale", "16th St Mission", 4.0, 1, 0),
        ("A", "2026-03-02T08:40:00", "Muni Bus", "Mission", None, 0.0, 1, 1),
        ("A", "2026-03-20T18:00:00", "Muni Metro", "Castro", None, 2.5, 2, 0),
        ("B", "2026-04-01T09:00:00", "Caltrain", "Palo Alto", "4th and King", 0, 3, 0),
    ]
    conn.executemany(
        "INSERT INTO boardings (account_number, ts, operator, mode, location,"
        " end_location, fare, source, source_ref, journey, transfer)"
        " VALUES (?, ?, 'x', ?, ?, ?, ?, 'csv', 'r', ?, ?)",
        rows,
    )
    conn.executemany(
        "INSERT INTO purchases (account_number, ts, kind, product, amount,"
        " category, source, source_ref) VALUES (?, ?, ?, ?, ?, ?, 'statement', 'p')",
        [
            ("B", "2026-03-01T07:00:00", "pass", "Caltrain Monthly", 184.8, "Caltrain"),
            ("A", "2026-03-05T07:00:00", "reload", "Cash value", 20.0, "Reload"),
        ],
    )
    conn.execute(
        "INSERT INTO raw_csv (trip_id, account_number, last_seen)"
        " VALUES ('t1', 'A', '2026-03-21 15:00:00'), ('t2', 'B', '2026-03-01 00:00:00')"
    )
    conn.commit()
    return QueryLayer(conn)


def test_rides_newest_first_with_transfers(rides_ql):
    rides = rides_ql.rides(["A", "B"])
    assert [r.mode for r in rides] == ["Caltrain", "Muni Metro", "Muni Bus", "BART"]
    assert [r.transfer for r in rides] == [False, False, True, False]
    assert rides[-1].end_location == "16th St Mission"


def test_rides_filters(rides_ql):
    march = RideFilter(start=date(2026, 3, 1), end=date(2026, 4, 1))
    assert len(rides_ql.rides(["A", "B"], march)) == 3
    bus = RideFilter(modes=["Muni Bus"])
    [ride] = rides_ql.rides(["A"], bus)
    # Still a transfer, though the BART boarding before it is filtered out.
    assert ride.transfer
    other = RideFilter(exclude_modes=["BART", "Muni Bus"])
    assert {r.mode for r in rides_ql.rides(["A"], other)} == {"Muni Metro"}
    for typed in ("16th St Mission", "16th st mission"):
        at = RideFilter(location=typed)
        assert [r.mode for r in rides_ql.rides(["A"], at)] == ["BART"]
    assert rides_ql.rides(["B"], bus) == []


def test_operator_ferry_means_all_three_ferries():
    sql, params = RideFilter(operator="Ferry").where()
    assert "operator IN (?, ?, ?)" in sql
    assert params == ["SF Bay Ferry", "Golden Gate Ferry", "Treasure Island Ferry"]
    sql, params = RideFilter(operator="BART").where()
    assert "operator = ?" in sql and params == ["BART"]


def test_rides_pages_by_cursor(rides_ql):
    first = rides_ql.rides(["A", "B"], limit=2)
    last = first[-1]
    rest = rides_ql.rides(["A", "B"], before=(last.ts.isoformat(), last.id))
    assert [r.mode for r in first + rest] == [
        "Caltrain",
        "Muni Metro",
        "Muni Bus",
        "BART",
    ]


def test_ride_stops(rides_ql):
    stops = rides_ql.ride_stops(["A"])
    assert set(stops) == {"Fruitvale", "16th St Mission", "Mission", "Castro"}
    assert rides_ql.ride_stops([]) == []


def test_ride_totals(rides_ql):
    count, fares = rides_ql.ride_totals(["A"], RideFilter(modes=["BART"]))
    assert (count, fares) == (1, pytest.approx(4.0))


def test_totals_between_counts_passes_not_reloads(rides_ql):
    count, spend = rides_ql.totals_between(
        ["A", "B"], date(2026, 3, 1), date(2026, 3, 3)
    )
    assert count == 2
    assert spend == pytest.approx(4.0 + 184.8)


def test_purchases_skip_reloads(rides_ql):
    got = rides_ql.purchases(["A", "B"], date(2026, 3, 1), date(2026, 4, 1))
    assert [p.product for p in got] == ["Caltrain Monthly"]


def test_data_as_of(rides_ql):
    assert rides_ql.data_as_of(["A", "B"]) == datetime(2026, 3, 21, 15, 0)
    assert rides_ql.data_as_of(["C"]) is None


def test_data_as_of_reads_the_last_fetch(rides_ql):
    """Once the import stamps a fetch, it counts even if no rides came back."""
    conn = rides_ql.conn
    conn.execute(
        "INSERT INTO users (id, email, last_fetched_at) VALUES"
        " ('u1', 'a@example.com', '2026-04-02 13:00:00'),"
        " ('u2', 'b@example.com', '2026-04-01 13:00:00')"
    )
    conn.execute(
        "INSERT INTO clipper_cards (id, user_id, account_number, card_name)"
        " VALUES ('c1', 'u1', 'A', 'A'), ('c2', 'u2', 'B', 'B')"
    )
    assert rides_ql.data_as_of(["A"]) == datetime(2026, 4, 2, 13, 0)
    # Two owners: the staler fetch.
    assert rides_ql.data_as_of(["A", "B"]) == datetime(2026, 4, 1, 13, 0)


def test_totals_for_spans_matches_totals_between(rides_ql):
    spans = [
        (date(2026, 3, 1), date(2026, 3, 3)),
        (date(2026, 2, 1), date(2026, 3, 1)),
    ]
    assert rides_ql.totals_for_spans(["A", "B"], spans) == [
        rides_ql.totals_between(["A", "B"], *span) for span in spans
    ]
    assert rides_ql.totals_for_spans([], spans) == [(0, 0.0), (0, 0.0)]
