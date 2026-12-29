"""Rebuild the derived tables from the raw ones, in one transaction.

Everything is worked out afresh each time, but only rows that differ from the
stored ones are written: most imports add a handful of rides, and Turso counts
every row written against a monthly limit.

Runs after every ingest, never from a web request, so the
dashboard reads either the old totals or the new ones, never a half-written
mix. Each boarding is tagged with the stations it started and ended at and
their published fare, from the reference files shipped with the code.

    uv run clippertv-rebuild
"""

from __future__ import annotations

import sys
from collections import Counter, defaultdict
from datetime import UTC, date, datetime

from clippertv import logs
from clippertv.data.db import Database, lock_for_writing, sync_rows
from clippertv.data.models import NEVER_MEMBER
from clippertv.derive.bike_prices import BikeRate
from clippertv.derive.build import (
    BIKE_RESERVATION,
    BikeMembership,
    BikeRide,
    BikeTrip,
    Built,
    CsvRow,
    ManualRow,
    MonthlyRow,
    OrderRow,
    StatementRow,
    bike_place,
    build,
)
from clippertv.ingest.clipper import ORDERS_START
from clippertv.ingest.lyft_bike import (
    BAY_AREA_KM,
    BAY_AREA_TAXES,
    LyftRide,
    coord,
    history_minutes,
    history_start,
    money,
    parse_renewal,
    parse_reservation,
    parse_ride,
    utc_text,
)
from clippertv.stations.aliases import Resolver
from clippertv.stations.fares import FareTable
from clippertv.stations.gtfs import Station, nearest
from clippertv.stations.reference import read_list_fares, read_stations


def _ts(text: str) -> datetime:
    """Stored timestamps, some with a '+00:00' that was really local time."""
    return datetime.fromisoformat(text).replace(tzinfo=None)


def _owners(db: Database) -> dict[str, str]:
    """account -> the user who has the card (the earliest, if several do)."""
    rows = db.execute(
        "SELECT account_number, user_id FROM clipper_cards"
        " ORDER BY created_at DESC, user_id DESC"
    ).fetchall()
    return {account: user for account, user in rows}


def _discount_cards(db: Database) -> set[str]:
    """Cards known to pay other than adult fares (Senior, Youth...)."""
    rows = db.execute(
        "SELECT account_number, card_type FROM clipper_cards"
        " WHERE card_type IS NOT NULL"
    ).fetchall()
    return {account for account, kind in rows if kind.casefold() != "adult"}


def _own_rider(first_name: str | None, riders: list[str]) -> str | None:
    """Which name on a rider's group-ride receipts is theirs.

    Whoever pays for a group ride gets every rider's receipt. Theirs carries
    their Lyft first name: the one matching their ClipperTV name, else the
    name on more of their group receipts than any other (they are on every
    group ride). None when that's a tie, and every receipt then counts as
    one of their rides.
    """
    names = {r.casefold() for r in riders}
    if first_name and first_name.casefold() in names:
        return first_name.casefold()
    top = Counter(r.casefold() for r in riders).most_common(2)
    if not top or (len(top) == 2 and top[0][1] == top[1][1]):
        return None
    return top[0][0]


def _bikes(
    db: Database, stations: list[Station]
) -> tuple[list[BikeRide], list[BikeMembership]]:
    """Ride, reservation and membership receipts among the stored Lyft Bike
    emails. A friend's fare on a group ride the rider paid for is marked as
    such, and a ride in another city is left out."""
    docks = {s.name for s in stations if s.system == "Bay Wheels"}
    rides: list[BikeRide] = []
    memberships: list[BikeMembership] = []
    rows = db.execute(
        "SELECT message_id, user_id, received_at, body FROM raw_lyft_email"
    ).fetchall()
    names: dict[str, str | None] = {}
    for user_id, name in db.execute("SELECT id, name FROM users").fetchall():
        names[user_id] = (name or "").split()[0] if (name or "").strip() else None
    # The same receipt forwarded twice arrives with a new message id: keep one,
    # so a friend's fare or a reservation isn't counted twice.
    seen: set[tuple[str, str]] = set()
    parsed = []
    for row in rows:
        ride = parse_ride(row[3])
        if ride is not None:
            key = (row[1], ride.receipt)
            if key in seen:
                continue
            seen.add(key)
        parsed.append((row, ride))
    group: dict[str, list[str]] = defaultdict(list)
    for (_, user_id, _, _), ride in parsed:
        if ride is not None and ride.rider:
            group[user_id].append(ride.rider)
    own = {u: _own_rider(names.get(u), riders) for u, riders in group.items()}
    receipted = {(row[1], ride.start, ride.bike) for row, ride in parsed if ride}
    rides.extend(_history_rides(db, receipted))

    for (message_id, user_id, received_at, body), ride in parsed:
        ref = f"lyft-email:{message_id}"
        mine = own.get(user_id)
        if ride is not None and _elsewhere(ride, docks):
            continue
        if ride is not None:
            guest = ride.rider and mine and ride.rider.casefold() != mine
            rides.append(
                BikeRide(
                    user_id,
                    ride.receipt,
                    ride.start,
                    ride.start_location,
                    ride.end_location,
                    ride.cost,
                    BikeRate(ride.per_minute, ride.unlock)
                    if ride.per_minute is not None
                    else None,
                    ride.minutes,
                    ref if guest else None,
                )
            )
            continue
        sent = datetime.fromisoformat(received_at)
        renewal = parse_renewal(body, sent)
        if renewal is not None:
            memberships.append(
                BikeMembership(user_id, ref, renewal.ts, renewal.product, renewal.total)
            )
            continue
        held = parse_reservation(body, sent)
        if held is not None and (user_id, held.receipt) not in seen:
            seen.add((user_id, held.receipt))
            memberships.append(
                BikeMembership(
                    user_id, ref, held.ts, BIKE_RESERVATION, held.total, "adjustment"
                )
            )
    return rides, memberships


def _history_rides(
    db: Database, receipted: set[tuple[str, datetime, str]]
) -> list[BikeRide]:
    """Rides on the ride history page that no receipt covers, with their price."""
    rides = []
    for user_id, day, start_time, duration, price, bike in db.execute(
        "SELECT user_id, day, start_time, duration, price, bike FROM raw_lyft_history"
    ).fetchall():
        start = history_start(day, start_time)
        if start is None or (user_id, start, bike) in receipted:
            continue
        rides.append(
            BikeRide(
                user_id,
                f"history:{start:%Y-%m-%dT%H:%M}:{bike}",
                start,
                None,
                None,
                money(price),
                minutes=history_minutes(duration),
            )
        )
    return rides


def _elsewhere(ride: LyftRide, docks: set[str]) -> bool:
    """Whether a receipt is for another city's bikes, going by its sales tax.

    One we don't recognize still counts as local when a dock here has its name.
    """
    return (
        ride.tax_place is not None
        and ride.tax_place not in BAY_AREA_TAXES
        and docks.isdisjoint(
            {bike_place(ride.start_location), bike_place(ride.end_location)}
        )
    )


def _bike_member_since(db: Database) -> dict[str, date]:
    """What riders said in Settings about being a Lyft Bike member."""
    rows = db.execute(
        "SELECT id, bike_member_since FROM users WHERE bike_member_since IS NOT NULL"
    ).fetchall()
    return {
        user_id: date.max if since == NEVER_MEMBER else date.fromisoformat(since)
        for user_id, since in rows
    }


def _bike_trips(db: Database, stations: list[Station]) -> list[BikeTrip]:
    """Bay Area rides from Lyft data downloads, each end snapped to the nearest
    dock. Rides in other cities stay in the raw table only."""
    docks = [s for s in stations if s.system == "Bay Wheels"]

    def dock(lat: str, lng: str) -> Station | None:
        point = coord(lat, lng)
        return nearest(docks, *point) if point else None

    trips = []
    for row in db.execute(
        "SELECT id, user_id, reserved_at, unlocked_at, dropped_off_at,"
        " start_lat, start_lng, destination_lat, destination_lng"
        " FROM raw_lyft_ride"
        " WHERE unlocked_at != ''"
    ).fetchall():
        rid, user_id, reserved, unlocked, dropped, slat, slng, elat, elng = row
        start = utc_text(unlocked)
        if start is None:
            continue
        origin = coord(slat, slng)
        if origin and docks and nearest(docks, *origin, BAY_AREA_KM) is None:
            continue
        a, b = dock(slat, slng), dock(elat, elng)
        trips.append(
            BikeTrip(
                user_id,
                rid,
                start,
                utc_text(reserved),
                utc_text(dropped),
                a.station_id if a else None,
                b.station_id if b else None,
                a.name if a else None,
                b.name if b else None,
            )
        )
    return trips


def load(db: Database, stations: list[Station] | None = None) -> Built:
    """Read every raw table and build the derived rows (no writes)."""
    if stations is None:
        stations = read_stations()
    csv_rows = [
        CsvRow(r[0], r[1], _ts(r[2]), _ts(r[3]) if r[3] else None, *r[4:])
        for r in db.execute(
            "SELECT trip_id, account_number, start_datetime, end_datetime,"
            " start_location,"
            " end_location, fare, operator, pass_type FROM raw_csv"
            " WHERE start_datetime IS NOT NULL"
        ).fetchall()
    ]
    # Bank-card rows have no places or purse; they go through the CSV path.
    bank_rows = [
        CsvRow(
            r[0],
            r[1],
            _ts(r[2]),
            _ts(r[3]) if r[3] else None,
            None,
            None,
            r[4],
            r[5],
            None,
        )
        for r in db.execute(
            "SELECT trip_id, account_number, start_datetime, end_datetime, fare,"
            " operator FROM raw_bankcard WHERE start_datetime IS NOT NULL"
        ).fetchall()
    ]
    statement_rows = [
        StatementRow(r[0], r[1], _ts(r[2]), *r[3:])
        for r in db.execute(
            "SELECT id, account_number, ts, txn_type, participant, product,"
            " location, route, txn_value FROM raw_statement"
        ).fetchall()
    ]
    monthly_rows = [
        MonthlyRow(r[0], r[1], _ts(r[2]), *r[3:])
        for r in db.execute(
            "SELECT id, account_number, ts, txn_type, location, route, product,"
            " debit, credit, manual_category FROM raw_monthly"
        ).fetchall()
    ]
    manual_rows = [
        ManualRow(r[0], r[1], date.fromisoformat(r[2][:10]), r[3])
        for r in db.execute(
            "SELECT id, account_number, start_datetime, operator FROM manual_trips"
        ).fetchall()
    ]
    order_rows = [
        OrderRow(r[0], r[1], _ts(r[2]), *r[3:])
        for r in db.execute(
            "SELECT id, account_number, ordered_at, order_type, products,"
            " order_status, amount FROM raw_orders WHERE ordered_at >= ?",
            [ORDERS_START.isoformat()],
        ).fetchall()
    ]
    bike_rides, bike_memberships = _bikes(db, stations)
    return build(
        csv_rows=csv_rows,
        statement_rows=statement_rows,
        monthly_rows=monthly_rows,
        manual_rows=manual_rows,
        owners=_owners(db),
        bank_rows=bank_rows,
        bike_trips=_bike_trips(db, stations),
        bike_rides=bike_rides,
        bike_memberships=bike_memberships,
        bike_member_since=_bike_member_since(db),
        order_rows=order_rows,
    )


def rebuild(db: Database) -> Built:
    """Bring boardings, purchases and monthly_totals up to date with the raw tables.

    Emits one ``rebuild`` event, with the row counts, how many rows had to be
    written, and database time.
    """
    with logs.event("rebuild") as ev:
        built, written = _rebuild(db)
        ev.update(
            boardings=len(built.boardings),
            purchases=len(built.purchases),
            monthly_rows=len(built.totals),
            rows_written=written,
        )
        return built


def _rebuild(db: Database) -> tuple[Built, int]:
    stations = read_stations()
    resolver = Resolver(stations)
    table = FareTable(read_list_fares())
    # Read and priced before the write lock is taken, to hold it only briefly.
    built = load(db, stations)
    # Our published fares are adult ones, so they say nothing about these.
    discount = _discount_cards(db)
    ends = [
        (b.station_id, b.end_station_id)
        if b.station_id or b.end_station_id
        else resolver.pair(
            b.operator, b.location, b.end_location, b.route, b.fare, b.ts.date()
        )
        for b in built.boardings
    ]
    with db.transaction():
        lock_for_writing(db, "boardings")
        written = sync_rows(
            db,
            "boardings",
            (
                "account_number",
                "ts",
                "operator",
                "mode",
                "location",
                "end_location",
                "route",
                "fare",
                "source",
                "source_ref",
                "journey",
                "transfer",
                "operator_seen",
                "station_id",
                "end_station_id",
                "list_fare",
                "fare_estimated",
            ),
            [
                (
                    b.account_number,
                    b.ts.isoformat(),
                    b.operator,
                    b.mode,
                    b.location,
                    b.end_location,
                    b.route,
                    round(b.fare, 4),
                    b.source,
                    b.source_ref,
                    b.journey,
                    int(b.transfer),
                    int(b.operator_seen),
                    *stops,
                    None
                    if b.account_number in discount
                    else table.price(*stops, b.ts.date()),
                    int(b.fare_estimated),
                )
                for b, stops in zip(built.boardings, ends, strict=True)
            ],
        )
        written += sync_rows(
            db,
            "purchases",
            (
                "account_number",
                "ts",
                "kind",
                "product",
                "amount",
                "category",
                "source",
                "source_ref",
            ),
            [
                (
                    p.account_number,
                    p.ts.isoformat(),
                    p.kind,
                    p.product,
                    round(p.amount, 4),
                    p.category,
                    p.source,
                    p.source_ref,
                )
                for p in built.purchases
            ],
        )
        written += sync_rows(
            db,
            "monthly_totals",
            (
                "account_number",
                "period",
                "category",
                "boardings",
                "journeys",
                "fares",
                "passes",
                "adjustments",
            ),
            [
                (
                    account,
                    period,
                    category,
                    t.boardings,
                    t.journeys,
                    round(t.fares, 2),
                    round(t.passes, 2),
                    round(t.adjustments, 2),
                )
                for (account, period, category), t in sorted(built.totals.items())
            ],
        )
        db.execute(
            "INSERT INTO rebuild_log (finished_at, boardings, purchases)"
            " VALUES (?, ?, ?)",
            [
                datetime.now(UTC).isoformat(timespec="seconds"),
                len(built.boardings),
                len(built.purchases),
            ],
        )
    return built, written


def main(argv: list[str] | None = None) -> int:
    logs.configure("rebuild")
    from clippertv.data.db import get_database

    rebuild(get_database())
    return 0


if __name__ == "__main__":
    sys.exit(main())
