"""Tests for the derived layer (made-up rows shaped like the real sources)."""

from datetime import date, datetime, timedelta

import pytest

from clippertv.derive.build import (
    CsvRow,
    ManualRow,
    MonthlyRow,
    StatementRow,
    build,
    from_csv,
    money,
)
from clippertv.derive.modes import (
    csv_bus_route,
    csv_muni_route,
    line_name,
    manual_mode,
    muni_mode,
)

K1, K2, B1 = "100000000001", "100000000002", "100000000003"
OWNERS = {K1: "kaveh", K2: "kaveh", B1: "bree"}
_ids = iter(range(1, 10_000))


def ts(s: str) -> datetime:
    return datetime.fromisoformat(s)


def stmt(
    account,
    when,
    txn_type,
    participant,
    value,
    *,
    product="Clipper Cash",
    location="",
    route="",
):
    return StatementRow(
        next(_ids),
        account,
        ts(when),
        txn_type,
        participant,
        product,
        location,
        route,
        value,
    )


def csv_row(account, when, op, fare, *, loc=None, pass_type="Cash Value"):
    return CsvRow(
        str(next(_ids)), account, ts(when), None, loc, None, fare, op, pass_type
    )


def monthly(
    account,
    when,
    txn_type,
    location,
    *,
    route="",
    product="Clipper Cash",
    debit="",
    credit="",
    category=None,
):
    return MonthlyRow(
        next(_ids),
        account,
        ts(when),
        txn_type,
        location,
        route,
        product,
        debit,
        credit,
        category,
    )


def run(csv=(), statements=(), months=(), manual=()):
    return build(
        csv_rows=list(csv),
        statement_rows=list(statements),
        monthly_rows=list(months),
        manual_rows=list(manual),
        owners=OWNERS,
    )


def test_money():
    assert money("$2.50") == 2.5
    assert money("(4.20)") == -4.2
    assert money("") == 0.0


@pytest.mark.parametrize(
    ("route", "location", "fare", "expected"),
    [
        ("38R", "SFM bus", 2.5, "Muni Bus"),
        ("N", "", 2.5, "Muni Metro"),
        ("F", "", 2.5, "Muni Streetcar"),
        ("PH", "", 8.0, "Cable Car"),
        ("MTANONE", "SFM bus", 7.0, "Cable Car"),
        ("MTANONE", "Castro", 2.5, "Muni Metro"),
        ("", "Balboa Park", 2.5, "Muni Bus"),
        ("", "Ortega St & 48th Ave (15828)", 2.85, "Muni Bus"),
    ],
)
def test_muni_mode(route, location, fare, expected):
    assert muni_mode(route, location, fare) == expected


@pytest.mark.parametrize(
    ("location", "route"),
    [
        ("Haight/Noriega", "7"),
        ("Van Ness/Mission", "49"),
        ("Ashbury/18th Street", "33"),
        ("Geary Rapid", "38R"),
        ("Bayshore B Express", "8BX"),
        ("Judah", "N"),
        ("Third", "T"),
        ("Market & Wharves", "F"),
        ("California", "1"),  # the bus, not the cable car
        ("Embarcadero", None),  # the subway station, not the E line
        ("Castro", None),
        ("Ortega St & 48th Ave (15828)", None),
        (None, None),
    ],
)
def test_csv_muni_route(location, route):
    assert csv_muni_route(location) == route


def test_line_name():
    assert line_name("Muni", "7") == "Haight/Noriega"
    assert line_name("Muni", "n") == "Judah"
    assert line_name("Muni", "POW") is None
    assert line_name("Muni", None) is None
    assert line_name("AC Transit", "NX") == "Grand Lake - Laurel Transbay"
    assert line_name("Petaluma Transit", "2") == ""  # "Route 2" says nothing


def test_csv_muni_bus_gets_its_line():
    row = csv_row(K1, "2026-12-01 08:00", "Muni", 2.85, loc="Haight/Noriega")
    [b] = from_csv([row], OWNERS)
    assert (b.route, b.mode) == ("7", "Muni Bus")


def test_manual_mode():
    assert manual_mode("Caltrain Entrance") == ("Caltrain", "Caltrain")
    assert manual_mode("Cable Car") == ("Muni", "Cable Car")
    assert manual_mode("Muni Metro") == ("Muni", "Muni Metro")


def test_caltrain_rebate_without_exit_row_nets_the_fare():
    built = run(
        statements=[
            stmt(
                K1,
                "2024-04-08T08:21:00",
                "Entry Tag",
                "Caltrain",
                "$14.45",
                location="4th and King (Caltrain)",
            ),
            stmt(
                K1,
                "2024-04-08T09:10:00",
                "Rebate on Exit Tag",
                "Caltrain",
                "$6.75",
                location="Palo Alto",
            ),
        ]
    )
    [b] = built.boardings
    assert b.fare == pytest.approx(7.70)
    assert b.end_location == "Palo Alto"
    assert b.mode == "Caltrain"


def test_a_late_booked_credit_refunds_the_entry_it_belongs_to():
    # Two Caltrain entries with no exit row; weeks later MTC books the two
    # rebates the card paid at the time, then a full refund of a later ride.
    def entry(when, value, location):
        return stmt(K1, when, "Entry Tag", "Caltrain", value, location=location)

    def credit(when, value):
        return stmt(K1, when, "Missing Credit Transaction", "MTC", value)

    built = run(
        statements=[
            entry("2023-09-26T09:03:00", "$14.45", "4th and King (Caltrain)"),
            entry("2023-09-26T17:13:00", "$9.95", "Palo Alto"),
            entry("2023-11-07T10:05:00", "$14.45", "4th and King (Caltrain)"),
            credit("2023-10-18T00:45:00", "$6.75"),
            credit("2023-10-19T00:44:00", "$2.25"),
            credit("2023-12-05T00:37:00", "$14.45"),
            credit("2023-12-06T00:37:00", "$1.00"),  # nothing left to refund
        ]
    )
    fares = [b.fare for b in sorted(built.boardings, key=lambda b: b.ts)]
    assert fares == pytest.approx([7.70, 7.70, 0.0])
    [leftover] = built.purchases
    assert leftover.amount == -1.0
    totals = {(k[1], k[2]): v for k, v in built.totals.items()}
    assert totals[("2023-09", "Caltrain")].fares == pytest.approx(15.40)
    assert totals[("2023-11", "Caltrain")].fares == 0.0


def test_bart_entry_and_exit_with_hvd_purse():
    built = run(
        statements=[
            stmt(
                K1,
                "2024-01-02T08:00:00",
                "Entry Tag",
                "BART",
                "$0.00",
                product="BART HVD 60/64",
            ),
            stmt(
                K1,
                "2024-01-02T08:30:00",
                "Exit Tag",
                "BART",
                "$6.40",
                product="BART HVD 60/64",
            ),
        ]
    )
    [b] = built.boardings
    assert b.fare == pytest.approx(6.0)


def test_csv_row_matching_the_same_cards_statement_is_dropped():
    built = run(
        statements=[
            stmt(
                K1,
                "2024-03-01T08:00:10",
                "Single Journey",
                "SF Muni",
                "$2.50",
                route="38R",
            )
        ],
        csv=[
            csv_row(K1, "2024-03-01T08:00:12", "Muni", 2.5),
            csv_row(K1, "2026-01-05T08:00:00", "Muni", 2.85, loc="Judah"),
        ],
    )
    assert [(b.source, b.mode) for b in built.boardings] == [
        ("statement", "Muni Bus"),
        ("csv", "Muni Metro"),
    ]


def test_a_second_card_tapping_seconds_later_is_kept():
    """Someone riding along on the owner's other card is a second boarding."""
    built = run(
        statements=[
            stmt(K1, "2024-06-22T23:06:22", "Single Journey", "SF Muni", "$2.50")
        ],
        csv=[csv_row(K2, "2024-06-22T23:06:42", "Muni", 2.5)],
    )
    assert sorted(b.account_number for b in built.boardings) == [K1, K2]


def test_monthly_rows_fill_only_what_the_owners_cards_lack():
    built = run(
        csv=[csv_row(K2, "2023-11-08T10:36:45", "Caltrain", 7.7)],
        months=[
            # Same ride as K2's CSV row, filed under K1: dropped.
            monthly(
                K1,
                "2023-11-08T10:36:00",
                "Dual-tag entry transaction, maximum fare deducted (purse debit)",
                "4th and King (Caltrain)",
                debit="14.45",
            ),
            monthly(
                K1,
                "2023-11-08T12:03:00",
                "Dual-tag exit transaction, fare adjustment (purse rebate)",
                "Palo Alto",
                credit="6.75",
            ),
            # A ride no card has: kept, with its route's mode.
            monthly(
                K1,
                "2022-05-01T09:00:00",
                "Single-tag fare payment",
                "SFM bus",
                route="N",
                debit="2.50",
            ),
            # A blank amount is $0, not NaN.
            monthly(
                K1,
                "2022-05-01T09:30:00",
                "Single-tag fare payment",
                "SFM bus",
                route="38",
                debit="",
            ),
        ],
    )
    got = sorted((b.source, b.mode, b.fare) for b in built.boardings)
    assert got == [
        ("csv", "Caltrain", 7.7),
        ("monthly", "Muni Bus", 0.0),
        ("monthly", "Muni Metro", 2.5),
    ]


def test_manual_rides_dedupe_across_lists_and_against_taps():
    built = run(
        statements=[
            stmt(K1, "2024-05-02T08:00:00", "Entry Tag", "Caltrain", "$7.70"),
        ],
        manual=[
            ManualRow(1, K1, date(2024, 5, 2), "Caltrain"),
            ManualRow(2, K1, date(2024, 5, 2), "Caltrain"),
            ManualRow(3, K1, date(2024, 5, 3), "Cable Car"),
        ],
        months=[
            monthly(
                K1,
                "2024-05-02T00:00:00",
                "Manual entry",
                "",
                category="Caltrain Entrance",
            ),
            monthly(
                K1, "2024-05-03T00:00:00", "Manual entry", "", category="Cable Car"
            ),
            monthly(
                K1, "2024-05-03T00:00:00", "Manual entry", "", category="Cable Car"
            ),
        ],
    )
    manual = sorted(
        (b.ts.date().day, b.mode) for b in built.boardings if b.source == "manual"
    )
    # May 2: two hand-entered Caltrain rides, one of them the tapped one.
    # May 3: the larger of the two lists' counts (2).
    assert manual == [(2, "Caltrain"), (3, "Cable Car"), (3, "Cable Car")]


def test_journeys_chain_within_two_hours_and_manual_rides_stand_alone():
    built = run(
        csv=[
            csv_row(K1, "2025-01-01T08:00:00", "Muni", 2.85),
            csv_row(K1, "2025-01-01T08:30:00", "BART", 4.0),
            csv_row(K1, "2025-01-01T10:30:00", "Muni", 0.0),  # >120 min after 08:00
            csv_row(K2, "2025-01-01T08:40:00", "Muni", 0.0),  # same owner, other card
            csv_row(B1, "2025-01-01T08:00:00", "Muni", 2.85),
        ],
        manual=[ManualRow(1, K1, date(2025, 1, 1), "Cable Car")],
    )
    journeys = {
        (b.account_number, b.ts.hour, b.ts.minute): b.journey for b in built.boardings
    }
    assert journeys[(K1, 8, 0)] == journeys[(K1, 8, 30)]
    # Chains run per card, so hiding K1 can't take K2's ride with it.
    assert journeys[(K2, 8, 40)] != journeys[(K1, 8, 0)]
    assert journeys[(K1, 10, 30)] != journeys[(K1, 8, 0)]
    assert journeys[(B1, 8, 0)] != journeys[(K1, 8, 0)]
    assert journeys[(K1, 0, 0)] not in {journeys[(K1, 8, 0)], journeys[(K1, 10, 30)]}
    flags = {
        (b.account_number, b.ts.hour, b.ts.minute): (b.transfer, b.operator_seen)
        for b in built.boardings
    }
    assert flags.pop((K1, 8, 30)) == (True, False)  # Muni, then BART
    assert set(flags.values()) == {(False, False)}
    total = sum(t.journeys for t in built.totals.values())
    assert total == 5
    k2 = sum(t.journeys for (acct, _, _), t in built.totals.items() if acct == K2)
    assert k2 == 1


def test_a_transfer_back_to_the_same_operator_is_marked():
    rides = [
        csv_row(K1, "2025-01-01T08:00:00", "Muni", 2.85),
        csv_row(K1, "2025-01-01T08:30:00", "BART", 4.0),
        csv_row(K1, "2025-01-01T09:00:00", "Muni", 0.0),
    ]
    built = run(csv=rides)
    flags = [(b.transfer, b.operator_seen) for b in built.boardings]
    assert flags == [(False, False), (True, False), (True, True)]


def test_a_new_ride_leaves_other_journeys_numbers_alone():
    rides = [
        csv_row(K1, "2025-01-02T08:00:00", "Muni", 2.85),
        csv_row(K2, "2025-01-02T08:00:00", "Muni", 2.85),
    ]
    earlier = csv_row(K1, "2025-01-01T08:00:00", "BART", 4.0)
    before = {b.source_ref: b.journey for b in run(csv=rides).boardings}
    after = {b.source_ref: b.journey for b in run(csv=[earlier, *rides]).boardings}
    assert len(after) == 3
    assert before.items() <= after.items()


def test_totals_count_passes_and_adjustments_but_not_reloads():
    built = run(
        statements=[
            stmt(
                B1,
                "2023-02-01T09:00:00",
                "Sales Transaction",
                "SF Muni",
                "$98.00",
                product="Muni Fastpass",
            ),
            stmt(
                B1,
                "2023-02-01T09:05:00",
                "Sales Transaction",
                "SF Muni",
                "$40.00",
                product="Clipper Cash",
            ),
            stmt(
                B1,
                "2023-02-02T09:00:00",
                "Single Journey",
                "SF Muni",
                "$0.00",
                route="N",
            ),
            stmt(
                B1,
                "2023-02-03T09:00:00",
                "Missing Debit Transaction",
                "SF Muni",
                "$2.50",
            ),
        ]
    )
    totals = {(k[1], k[2]): v for k, v in built.totals.items()}
    metro = totals[("2023-02", "Muni Metro")]
    assert metro.boardings == 1
    assert metro.passes == 98.0
    assert totals[("2023-02", "Muni Bus")].adjustments == 2.5
    assert sum(t.passes + t.adjustments + t.fares for t in totals.values()) == 100.5


def test_matching_pairs_as_many_duplicates_as_possible():
    from clippertv.derive.build import MATCH_WINDOW, _match

    kept = [ts("2024-01-01T08:00:00"), ts("2024-01-01T08:03:00")]
    candidates = [ts("2024-01-01T08:01:40"), ts("2024-01-01T08:04:30")]
    assert _match(kept, candidates, MATCH_WINDOW) == {0, 1}


def test_a_hand_entered_exit_is_not_a_ride():
    built = run(
        months=[
            monthly(
                K1,
                "2024-05-02T00:00:00",
                "Manual entry",
                "",
                category="Caltrain Entrance",
            ),
            monthly(
                K1, "2024-05-02T00:00:00", "Manual entry", "", category="Caltrain Exit"
            ),
        ]
    )
    assert [b.mode for b in built.boardings] == ["Caltrain"]


def test_a_stray_rebate_touches_no_old_or_rebated_boarding():
    built = run(
        statements=[
            stmt(K1, "2024-04-08T08:21:00", "Entry Tag", "Caltrain", "$14.45"),
            stmt(K1, "2024-04-08T09:10:00", "Rebate on Exit Tag", "Caltrain", "$6.75"),
            stmt(K1, "2024-04-08T09:11:00", "Rebate on Exit Tag", "Caltrain", "$6.75"),
            stmt(K1, "2024-04-10T09:00:00", "Rebate on Exit Tag", "Caltrain", "$6.75"),
        ]
    )
    [b] = built.boardings
    assert b.fare == pytest.approx(7.70)


def test_a_manual_ride_does_not_split_a_chain_across_midnight():
    built = run(
        csv=[
            csv_row(K1, "2025-01-01T23:50:00", "Muni", 2.85),
            csv_row(K1, "2025-01-02T00:20:00", "Muni", 0.0),
        ],
        manual=[ManualRow(1, K1, date(2025, 1, 2), "Cable Car")],
    )
    tapped = {b.journey for b in built.boardings if b.source == "csv"}
    manual = {b.journey for b in built.boardings if b.source == "manual"}
    assert len(tapped) == 1
    assert manual.isdisjoint(tapped)


def test_a_rebate_days_after_an_open_entry_is_ignored():
    built = run(
        statements=[
            stmt(K1, "2024-04-08T08:21:00", "Entry Tag", "Caltrain", "$14.45"),
            stmt(K1, "2024-04-10T09:00:00", "Rebate on Exit Tag", "Caltrain", "$6.75"),
        ]
    )
    [b] = built.boardings
    assert b.fare == pytest.approx(14.45)


def test_an_operator_never_seen_before_keeps_its_own_name():
    # A new rider's WestCAT bus, then BART: nothing is dropped or renamed, the
    # bus gets its own category, and the two chain into one journey.
    built = run(
        csv=[
            csv_row(K1, "2026-12-01T08:00:00", "WestCAT", 2.5, loc="Hercules"),
            csv_row(K1, "2026-12-01T08:40:00", "BART", 1.85, loc="El Cerrito"),
        ]
    )
    assert [(b.operator, b.mode) for b in built.boardings] == [
        ("WestCAT", "WestCAT"),
        ("BART", "BART"),
    ]
    assert len({b.journey for b in built.boardings}) == 1
    assert built.totals[(K1, "2026-12", "WestCAT")].fares == pytest.approx(2.5)


def test_bank_card_taps_are_boardings_of_their_own_card():
    bank = "bank-0123456789ab"
    owners = {**OWNERS, bank: "kaveh"}
    taps = [
        CsvRow(
            "1",
            bank,
            ts("2026-12-12T17:12:38"),
            ts("2026-12-12T17:42:40"),
            None,
            None,
            5.10,
            "WETA",
            None,
        ),
        CsvRow(
            "2", bank, ts("2026-12-12T18:05:47"), None, None, None, 0.0, "Muni", None
        ),
    ]
    built = build(
        csv_rows=[csv_row(K1, "2026-12-12T08:00:00", "Muni", 2.85, loc="Judah")],
        statement_rows=[],
        monthly_rows=[],
        manual_rows=[],
        owners=owners,
        bank_rows=taps,
    )
    on_bank = [b for b in built.boardings if b.account_number == bank]
    assert [(b.operator, b.mode, b.fare, b.source) for b in on_bank] == [
        ("SF Bay Ferry", "SF Bay Ferry", 5.10, "bankcard"),
        ("Muni", "Muni Bus", 0.0, "bankcard"),
    ]
    assert {b.owner for b in on_bank} == {"kaveh"}
    assert on_bank[0].source_ref == "bankcard:1"
    # The Clipper card's ride is untouched, and counted on its own card.
    assert sum(t.boardings for k, t in built.totals.items() if k[0] == K1) == 1
    assert built.totals[(bank, "2026-12", "SF Bay Ferry")].fares == pytest.approx(5.10)


def test_bike_rides_are_their_own_journeys_and_dedupe_by_receipt():
    from clippertv.derive.build import BikeRide, bike_account

    ride = BikeRide("kaveh", "r1", ts("2026-12-01 08:00"), "Home", "16th St BART", 2.0)
    built = build(
        csv_rows=[csv_row(K1, "2026-12-01 08:20", "BART", 3.0, loc="16th St")],
        statement_rows=[],
        monthly_rows=[],
        manual_rows=[],
        owners=OWNERS,
        bike_rides=[ride, ride],
    )
    bike = [b for b in built.boardings if b.source == "lyft"]
    assert len(bike) == 1
    assert bike[0].account_number == bike_account("kaveh")
    assert bike[0].mode == "Lyft Bike"
    # Journeys chain per account, so a ride to BART doesn't join the BART trip.
    assert len({b.journey for b in built.boardings}) == 2


def test_back_to_back_bike_rides_are_separate_journeys_with_tidy_places():
    from clippertv.derive.build import BikeRide

    rides = [
        BikeRide("kaveh", "r1", ts("2026-12-01 08:00"), "Home", "Post St", 1.0),
        BikeRide(
            "kaveh",
            "r2",
            ts("2026-12-01 08:10"),
            "100 1st St, San Francisco, CA 94105-2631, United States",
            "VIRTUAL STATION: Salesforce Tower",
            1.0,
        ),
    ]
    built = build(
        csv_rows=[],
        statement_rows=[],
        monthly_rows=[],
        manual_rows=[],
        owners=OWNERS,
        bike_rides=rides,
    )
    assert len({b.journey for b in built.boardings}) == 2
    second = max(built.boardings, key=lambda b: b.ts)
    assert (second.location, second.end_location) == ("100 1st St", "Salesforce Tower")


def test_a_ride_without_receipt_uses_a_near_receipts_rate_else_the_published():
    from clippertv.derive.bike_prices import BikeRate
    from clippertv.derive.build import BikeRide, BikeTrip

    def trip(i, start, minutes):
        t = ts(start)
        return BikeTrip(
            "kaveh", i, t, None, t + timedelta(minutes=minutes), None, None, None, None
        )

    receipt = BikeRide(
        "kaveh", "r1", ts("2026-12-01 08:00"), None, None, 1.0, BikeRate(0.30)
    )
    built = build(
        csv_rows=[],
        statement_rows=[],
        monthly_rows=[],
        manual_rows=[],
        owners=OWNERS,
        bike_trips=[trip(1, "2026-12-10 08:00", 10), trip(2, "2022-06-01 08:00", 10)],
        bike_rides=[receipt],
    )
    fares = {b.ts.year: b.fare for b in built.boardings if b.fare_estimated}
    assert fares == {2026: 3.26, 2022: 2.17}  # $0.30 own rate; $0.20 published


def test_csv_bus_route():
    assert csv_bus_route("Golden Gate Transit", "150") == "150"
    assert csv_bus_route("SamTrans", "CX") == "CX"
    assert csv_bus_route("AC Transit", "Telegraph & 40th") is None
    assert csv_bus_route("BART", "MONT") is None
    assert csv_bus_route("Muni", "7") is None


ENTRY = "Dual-tag entry transaction, maximum fare deducted (purse debit)"
EXIT = "Dual-tag exit transaction, fare adjustment (purse rebate)"


def test_muni_under_its_agencys_name_is_still_muni():
    stop = "Ortega St & 48th Ave (15828)"
    built = run(csv=[csv_row(K1, "2026-04-01 09:00", "SFMTA", 2.85, loc=stop)])
    [b] = built.boardings
    assert (b.operator, b.mode) == ("Muni", "Muni Bus")


def test_each_ferry_is_its_own_operator():
    built = run(
        csv=[
            csv_row(K1, "2026-11-01 09:00", "WETA", 5.10, loc="Oakland"),
            csv_row(K1, "2026-11-02 09:00", "Golden Gate Ferry", 8.75),
        ],
        months=[
            monthly(
                K1,
                "2022-07-01 09:00",
                "Single-tag fare payment",
                "Larkspur (GGF)",
                route="L-SF",
                debit="8.75",
            ),
            monthly(
                K1,
                "2022-07-02 09:00",
                ENTRY,
                "Ferry Building/Downtown SF",
                route="FERRY",
                debit="9.00",
            ),
            monthly(
                K1, "2022-07-02 09:30", EXIT, "Oakland", route="FERRY", credit="4.00"
            ),
        ],
    )
    ops = sorted((b.ts.date().isoformat(), b.operator, b.mode) for b in built.boardings)
    assert ops == [
        ("2022-07-01", "Golden Gate Ferry", "Golden Gate Ferry"),
        ("2022-07-02", "SF Bay Ferry", "SF Bay Ferry"),
        ("2026-11-01", "SF Bay Ferry", "SF Bay Ferry"),
        ("2026-11-02", "Golden Gate Ferry", "Golden Gate Ferry"),
    ]


def test_a_ride_off_at_treasure_island_is_its_ferry():
    built = run(
        months=[
            monthly(
                K1,
                "2022-07-04 09:30",
                ENTRY,
                "Ferry Building/Downtown SF",
                route="FERRY",
                debit="0.00",
            ),
            monthly(
                K1,
                "2022-07-04 09:45",
                EXIT,
                "Treasure Island",
                route="FERRY",
                credit="0.00",
            ),
        ],
    )
    [b] = built.boardings
    assert (b.operator, b.mode) == ("Treasure Island Ferry", "Treasure Island Ferry")
    assert (b.location, b.end_location) == (
        "Ferry Building/Downtown SF",
        "Treasure Island",
    )


def _bikes_built(trips, rides, member_since=None):
    built = build(
        csv_rows=[],
        statement_rows=[],
        monthly_rows=[],
        manual_rows=[],
        owners=OWNERS,
        bike_trips=trips,
        bike_rides=rides,
        bike_member_since=member_since,
    )
    return sorted(built.boardings, key=lambda b: b.ts), built.purchases


def _bike_trip(i, start, minutes):
    from clippertv.derive.build import BikeTrip

    t = ts(start)
    return BikeTrip(
        "kaveh", i, t, None, t + timedelta(minutes=minutes), None, None, None, None
    )


def test_a_failed_unlock_does_not_take_the_real_rides_receipt():
    from clippertv.derive.build import BikeRide

    receipt = BikeRide(
        "kaveh", "r1", ts("2026-12-01 08:00"), "A", "B", 4.0, None, minutes=20
    )
    trips = [
        _bike_trip(1, "2026-12-01 08:00", 1),
        _bike_trip(2, "2026-12-01 08:02", 20),
    ]
    bikes, _ = _bikes_built(trips, [receipt])
    assert [(b.fare_estimated, b.fare) for b in bikes] == [(True, 0.18), (False, 4.0)]


def test_a_friends_group_ride_is_spend_and_not_a_ride():
    from clippertv.derive.build import BikeRide

    at = ts("2026-12-01 08:00")
    mine = BikeRide("kaveh", "r1", at, "A", "B", 2.0, None, 10)
    friend = BikeRide("kaveh", "r2", at, "A", "B", 3.0, None, 10, guest_ref="mail:2")
    trips = [
        _bike_trip(1, "2026-12-01 08:00", 10),
        _bike_trip(2, "2026-12-01 08:01", 10),
    ]
    bikes, purchases = _bikes_built(trips, [friend, mine])
    assert [b.fare for b in bikes] == [2.0]
    assert [(p.kind, p.amount, p.source_ref) for p in purchases] == [
        ("adjustment", 3.0, "mail:2")
    ]


def test_estimates_follow_membership():
    from datetime import date

    from clippertv.derive.bike_prices import BikeRate
    from clippertv.derive.build import BikeRide

    trips = [
        _bike_trip(1, "2024-12-20 08:00", 10),
        _bike_trip(2, "2025-01-20 08:00", 10),
    ]
    non_member, member = 7.59, 1.63  # $3.99 + $0.30 a minute; $0.15 a minute

    def fares(rides=(), since=None):
        bikes, _ = _bikes_built(trips, rides, {"kaveh": since} if since else None)
        return [b.fare for b in bikes if b.fare_estimated]

    assert fares() == [member, member]
    assert fares(since=date(2025, 1, 18)) == [non_member, member]
    assert fares(since=date.max) == [non_member, non_member]
    # With no answer in Settings, a receipt from around then settles it...
    paid = BikeRide(
        "kaveh", "r1", ts("2024-12-11 08:00"), None, None, 9.0, BikeRate(0.30, 3.99)
    )
    assert fares([paid]) == [non_member, non_member]
    # ...and one from before they joined says nothing about after.
    assert fares([paid], since=date(2025, 1, 18)) == [non_member, member]


def test_a_receipt_from_before_a_price_change_does_not_set_the_new_price():
    from clippertv.derive.bike_prices import BikeRate
    from clippertv.derive.build import BikeRide

    old = BikeRide(
        "kaveh", "r1", ts("2026-01-15 08:00"), None, None, 1.0, BikeRate(0.15)
    )
    bikes, _ = _bikes_built([_bike_trip(1, "2026-01-25 08:00", 10)], [old])
    assert [b.fare for b in bikes if b.fare_estimated] == [1.85]  # at $0.17


def test_rides_go_under_their_lines_own_name():
    def tap(when, participant, route, value="$2.50"):
        return stmt("111", when, "Single Journey", participant, value, route=route)

    built = run(
        csv=[csv_row("222", "2026-03-01T08:00:00", "AC Transit", 2.5, loc="301")],
        statements=[
            tap("2024-04-01T12:00:00", "SF Muni", "CC60", "$8.00"),
            tap("2024-01-01T12:00:00", "SF Muni", "15BH"),
            tap("2024-06-01T12:00:00", "AC Transit", "137", "$6.00"),
            tap("2024-06-02T12:00:00", "AC Transit", "372"),
            tap("2024-06-04T12:00:00", "AC Transit", "124", "$6.00"),
            tap("2024-06-05T12:00:00", "AC Transit", "129", "$6.00"),
            tap("2024-06-03T12:00:00", "Golden Gate Transit", "61", "$1.80"),
        ],
    )
    rides = {b.ts.isoformat()[:10]: b for b in built.boardings}
    assert {d: (b.operator, b.mode, b.route) for d, b in rides.items()} == {
        "2024-04-01": ("Muni", "Cable Car", "PH"),
        "2024-01-01": ("Muni", "Muni Bus", "15"),
        "2024-06-01": ("Dumbarton Express", "Dumbarton Express", None),
        "2024-06-02": ("AC Transit", "AC Transit", "372"),
        "2024-06-04": ("AC Transit", "AC Transit", "NL"),
        "2024-06-05": ("AC Transit", "AC Transit", "NX"),
        "2024-06-03": ("Marin Transit", "Marin Transit", "61"),
        "2026-03-01": ("AC Transit", "AC Transit", "1T"),
    }
    assert rides["2026-03-01"].location == "1T"
    assert built.totals[("111", "2024-06", "Dumbarton Express")].boardings == 1


def test_a_tap_at_the_union_square_subway_station_is_metro():
    (b,) = run(
        csv=[csv_row("111", "2026-01-01T12:00:00", "Muni", 2.85, loc="Union Square")]
    ).boardings
    assert b.mode == "Muni Metro"
