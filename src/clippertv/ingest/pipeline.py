"""Store Clipper's ride-history and order-history CSVs as delivered.

Each row is upserted into ``raw_csv`` on its TRIP ID: a new trip is inserted,
and a trip Clipper sends again with a corrected fare or exit is updated.
Nothing here decides what a row means; that happens when the derived tables
are rebuilt from the raw ones.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from clippertv.data.db import Database, insert_rows
from clippertv.derive.passes import is_sale, unfamiliar
from clippertv.ingest.clipper import CsvRide, Order

_COLUMNS = (
    "trip_id",
    "account_number",
    "start_datetime",
    "end_datetime",
    "start_location",
    "end_location",
    "fare",
    "operator",
    "pass_type",
)
_IN_CHUNK = 200


@dataclass
class StoreResult:
    new: int = 0
    updated: int = 0
    accounts: list[str] = field(default_factory=list)
    # Rows Clipper sent (new, corrected or unchanged) and each card's newest
    # ride in them, so "0 new" can be told apart from "Clipper sent nothing".
    seen: int = 0
    newest: dict[str, str] = field(default_factory=dict)
    # Operator and PASS names stored for the first time ever, so a new agency
    # or fare product (a youth pass, BayPass) can be checked by a person.
    new_operators: list[str] = field(default_factory=list)
    new_passes: list[str] = field(default_factory=list)


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def _values(ride: CsvRide) -> tuple[Any, ...]:
    return (
        ride.trip_id,
        ride.account_number,
        _iso(ride.start_datetime),
        _iso(ride.end_datetime),
        ride.start_location,
        ride.end_location,
        ride.fare,
        ride.operator,
        ride.pass_type,
    )


def _existing(db: Database, trip_ids: Sequence[str]) -> dict[str, tuple[Any, ...]]:
    found: dict[str, tuple[Any, ...]] = {}
    cols = ", ".join(_COLUMNS)
    for i in range(0, len(trip_ids), _IN_CHUNK):
        part = trip_ids[i : i + _IN_CHUNK]
        marks = ", ".join("?" * len(part))
        rows = db.execute(
            f"SELECT {cols} FROM raw_csv WHERE trip_id IN ({marks})", list(part)
        ).fetchall()
        for row in rows:
            found[row[0]] = tuple(row)
    return found


def _unseen(
    db: Database, column: str, values: set[str], table: str = "raw_csv"
) -> list[str]:
    """Which of ``values`` no stored row has in ``column`` yet."""
    if not values:
        return []
    marks = ", ".join("?" * len(values))
    rows = db.execute(
        f"SELECT DISTINCT {column} FROM {table} WHERE {column} IN ({marks})",
        sorted(values),
    ).fetchall()
    return sorted(values - {row[0] for row in rows})


def store_rides(db: Database, rides: Sequence[CsvRide]) -> StoreResult:
    """Upsert rides into raw_csv in one transaction; report new and changed."""
    if not rides:
        return StoreResult()

    latest = {ride.trip_id: ride for ride in rides}  # a repeated row: last wins
    now = datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S")

    with db.transaction():
        existing = _existing(db, list(latest))
        new_rows: list[tuple[Any, ...]] = []
        changed: list[tuple[Any, ...]] = []
        for trip_id, ride in latest.items():
            values = _values(ride)
            old = existing.get(trip_id)
            if old is None:
                new_rows.append(values)
            elif old != values:
                changed.append(values)

        # Before the insert, so "never stored" means before this batch.
        new_operators = _unseen(db, "operator", {v[7] for v in new_rows if v[7]})
        new_passes = _unseen(db, "pass_type", {v[8] for v in new_rows if v[8]})
        insert_rows(
            db,
            "raw_csv",
            _COLUMNS + ("first_seen", "last_seen"),
            [v + (now, now) for v in new_rows],
        )
        sets = ", ".join(f"{c} = ?" for c in _COLUMNS[1:])
        for values in changed:
            db.execute(
                f"UPDATE raw_csv SET {sets}, last_seen = ? WHERE trip_id = ?",
                [*values[1:], now, values[0]],
            )
        corrected = {values[0] for values in changed}
        unchanged = [tid for tid in existing if tid not in corrected]
        for i in range(0, len(unchanged), _IN_CHUNK):
            part = unchanged[i : i + _IN_CHUNK]
            marks = ", ".join("?" * len(part))
            db.execute(
                f"UPDATE raw_csv SET last_seen = ? WHERE trip_id IN ({marks})",
                [now, *part],
            )

    newest: dict[str, str] = {}
    for ride in latest.values():
        when = _iso(ride.start_datetime)
        if when and when > newest.get(ride.account_number, ""):
            newest[ride.account_number] = when
    return StoreResult(
        new=len(new_rows),
        updated=len(changed),
        accounts=sorted({ride.account_number for ride in rides}),
        seen=len(latest),
        newest=newest,
        new_operators=new_operators,
        new_passes=new_passes,
    )


_ORDER_KEY = ("account_number", "order_number", "ordered_at", "order_type", "products")
_ORDER_COLUMNS = (*_ORDER_KEY, "order_status", "amount")


@dataclass
class OrdersResult:
    seen: int = 0
    new: int = 0
    # Products that aren't cash, and kinds of refund, never stored before:
    # worth a person's look, since their names decide what counts as spending.
    first_sightings: list[str] = field(default_factory=list)


def store_orders(
    db: Database, orders: Sequence[Order], card_names: Collection[str] = ()
) -> OrdersResult:
    """Upsert orders into raw_orders; only new and changed rows are written.

    ``card_names`` are the account's card nicknames: an order for a new card
    lists its name among the products.
    """
    if not orders:
        return OrdersResult()
    latest = {
        row[:5]: row
        for row in (
            (
                o.account_number,
                o.order_number,
                o.ordered_at.isoformat(),
                o.order_type,
                o.products,
                o.status,
                o.amount,
            )
            for o in orders
        )
    }
    accounts = sorted({key[0] for key in latest})
    now = datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S")
    marks = ", ".join("?" * len(accounts))
    with db.transaction():
        stored = {
            tuple(row[:5]): tuple(row)
            for row in db.execute(
                f"SELECT {', '.join(_ORDER_COLUMNS)} FROM raw_orders"
                f" WHERE account_number IN ({marks})",
                accounts,
            ).fetchall()
        }
        new = [row for key, row in latest.items() if key not in stored]
        products = _unseen(
            db,
            "products",
            {
                row[4]
                for row in new
                if is_sale(row[3]) and unfamiliar(row[4], card_names)
            },
            "raw_orders",
        )
        refunds = _unseen(
            db,
            "order_type",
            {row[3] for row in new if "refund" in row[3].casefold()},
            "raw_orders",
        )
        insert_rows(
            db,
            "raw_orders",
            (*_ORDER_COLUMNS, "first_seen", "last_changed"),
            [(*row, now, now) for row in new],
        )
        where = " AND ".join(f"{c} = ?" for c in _ORDER_KEY)
        for key, row in latest.items():
            if key in stored and stored[key] != row:
                db.execute(
                    "UPDATE raw_orders SET order_status = ?, amount = ?,"
                    f" last_changed = ? WHERE {where}",
                    [*row[5:], now, *key],
                )
    sightings = sorted({unfamiliar(p, card_names) or p for p in products})
    return OrdersResult(len(latest), len(new), [*sightings, *refunds])
