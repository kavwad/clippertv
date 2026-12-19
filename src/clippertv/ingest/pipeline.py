"""Store Clipper's ride-history CSV exactly as delivered.

Each row is upserted into ``raw_csv`` on its TRIP ID: a new trip is inserted,
and a trip Clipper sends again with a corrected fare or exit is updated.
Nothing here decides what a row means; that happens when the derived tables
are rebuilt from the raw ones.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from clippertv.data.db import Database, insert_rows
from clippertv.ingest.clipper import CsvRide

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
# Until the dashboard reads the derived tables, new rides also go to the
# old trips table, which it still reads.
_LEGACY_COLUMNS = _COLUMNS[1:] + ("trip_id",)
_IN_CHUNK = 200


@dataclass
class StoreResult:
    new: int = 0
    updated: int = 0
    accounts: list[str] = field(default_factory=list)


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
        seen = [tid for tid in existing if tid in latest]
        for i in range(0, len(seen), _IN_CHUNK):
            part = seen[i : i + _IN_CHUNK]
            marks = ", ".join("?" * len(part))
            db.execute(
                f"UPDATE raw_csv SET last_seen = ? WHERE trip_id IN ({marks})",
                [now, *part],
            )

        # Changed rows too: one stored without a start time is missing there,
        # and OR IGNORE leaves rows the old table already has alone.
        insert_rows(
            db,
            "trips",
            _LEGACY_COLUMNS,
            [v[1:] + (v[0],) for v in new_rows + changed if v[2] is not None],
            verb="INSERT OR IGNORE",
        )

    return StoreResult(
        new=len(new_rows),
        updated=len(changed),
        accounts=sorted({ride.account_number for ride in rides}),
    )
