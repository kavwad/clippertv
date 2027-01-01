"""Clipper's contactless bank-card trip history, uploaded by the rider.

Taps made with a credit or debit card (or a phone wallet) aren't in the
Clipper account's ride CSV. clippercard.com/bankcardtriphistory shows them
only to someone who enters the card's number, expiry and security code, and
ClipperTV never asks for or keeps those. So riders download the CSV there
and upload it in Settings, choosing which of their bank cards it is for.

The file has five columns and names no card or place::

    "END DATE/TIME","FARE","OPERATOR","START DATE/TIME","TRIP ID"
    "N/A","$2.85","Muni","12/12/2026 23:14:28","106676031"

Rows are upserted into ``raw_bankcard`` on TRIP ID, exactly as delivered,
so uploading overlapping ranges again adds only what is new.
"""

from __future__ import annotations

import csv
import io
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from clippertv.config import LOCAL_TZ
from clippertv.data.db import Database, insert_rows
from clippertv.data.models import ClipperCard
from clippertv.ingest.clipper import _fare, _text, _when

HEADERS = {"END DATE/TIME", "FARE", "OPERATOR", "START DATE/TIME", "TRIP ID"}
# Uploads are a few hundred rows a month; anything far bigger isn't this file.
MAX_BYTES = 2_000_000

_COLUMNS = (
    "trip_id",
    "account_number",
    "start_datetime",
    "end_datetime",
    "fare",
    "operator",
)
_IN_CHUNK = 200


class NotBankCardCsv(ValueError):
    """The upload isn't a bank-card trip history CSV; the message says why."""


@dataclass(frozen=True)
class BankRide:
    """One row of the bank-card trip history, with "N/A" blanks as None."""

    trip_id: str
    start_datetime: datetime
    end_datetime: datetime | None
    fare: float | None
    operator: str


def parse_bankcard_csv(content: str) -> list[BankRide]:
    """Parse the bank-card trip history CSV; raise NotBankCardCsv if it isn't.

    Values are kept as Clipper sent them: only blanks become None, dates
    become datetimes and "$2.85" becomes 2.85. Rows without a TRIP ID are
    skipped, since nothing could tell a re-sent row from a new one. A start
    time that doesn't parse rejects the whole file rather than storing a
    ride the dashboard could never place.
    """
    text = (content or "").removeprefix("\ufeff")
    reader = csv.DictReader(io.StringIO(text))
    headers = {h.strip().upper() for h in reader.fieldnames or []}
    if "ACCOUNT NUMBER" in headers:
        raise NotBankCardCsv(
            "That's the ride history of a Clipper card. ClipperTV already"
            " imports it every morning, so there's no need to upload it."
        )
    if HEADERS - headers:
        raise NotBankCardCsv(
            "That doesn't look like a bank card trip history from Clipper."
            " Download it again from Clipper's Bank Card Trip History page"
            " and upload the CSV file as it is."
        )

    rides = []
    for row in reader:
        row = {(k or "").strip().upper(): v for k, v in row.items()}
        trip_id = _text(row.get("TRIP ID"))
        if not trip_id:
            continue
        start = _when(row.get("START DATE/TIME"))
        if start is None:
            raise NotBankCardCsv(
                f"Couldn't read the start time of trip {trip_id}"
                f" ({row.get('START DATE/TIME')!r}), so nothing was saved."
                " Upload the CSV exactly as Clipper downloads it."
            )
        try:
            fare = _fare(row.get("FARE"))
        except ValueError:
            fare = None
        rides.append(
            BankRide(
                trip_id=trip_id,
                start_datetime=start,
                end_datetime=_when(row.get("END DATE/TIME")),
                fare=fare,
                operator=(row.get("OPERATOR") or "").strip(),
            )
        )
    return rides


@dataclass
class BankStoreResult:
    seen: int = 0
    new: int = 0
    updated: int = 0
    # Rows the rider had filed under another of their bank cards.
    moved: int = 0
    # Rows already in the CSV of one of the rider's own Clipper cards.
    on_clipper_card: int = 0


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def _values(account: str, ride: BankRide) -> tuple[Any, ...]:
    return (
        ride.trip_id,
        account,
        _iso(ride.start_datetime),
        _iso(ride.end_datetime),
        ride.fare,
        ride.operator,
    )


def _in_chunks(
    db: Database, sql: str, ids: Sequence[str], *params: Any
) -> list[tuple[Any, ...]]:
    """Run ``sql`` (with one ``{marks}``, after ``params``) over ids, 200 at a time."""
    out: list[tuple[Any, ...]] = []
    for i in range(0, len(ids), _IN_CHUNK):
        part = list(ids[i : i + _IN_CHUNK])
        marks = ", ".join("?" * len(part))
        rows = db.execute(sql.format(marks=marks), [*params, *part]).fetchall()
        out.extend(tuple(r) for r in rows)
    return out


def store_bank_rides(
    db: Database, user_id: str, account_number: str, rides: Sequence[BankRide]
) -> BankStoreResult:
    """Upsert one upload into raw_bankcard for the user's bank card.

    Rows are the uploader's own: other users' rows are never read or
    touched. A trip the user filed under another of their bank cards moves to
    this one (they picked the wrong card last time), and one already in their
    own Clipper card's CSV is left out, so it isn't counted twice. The card's
    ``uploaded_at`` is stamped even when the file had no rides.
    """
    latest = {ride.trip_id: ride for ride in rides}  # a repeated row: last wins
    ids = list(latest)
    now = datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S")
    result = BankStoreResult(seen=len(latest))

    with db.transaction():
        on_card = {
            r[0]
            for r in _in_chunks(
                db,
                "SELECT trip_id FROM raw_csv WHERE account_number IN"
                " (SELECT account_number FROM clipper_cards WHERE user_id = ?)"
                " AND trip_id IN ({marks})",
                ids,
                user_id,
            )
        }
        cols = ", ".join(_COLUMNS)
        existing = {
            r[0]: r
            for r in _in_chunks(
                db,
                f"SELECT {cols} FROM raw_bankcard"
                " WHERE user_id = ? AND trip_id IN ({marks})",
                ids,
                user_id,
            )
        }

        new_rows: list[tuple[Any, ...]] = []
        changed: list[tuple[Any, ...]] = []
        touched: list[str] = []
        for trip_id, ride in latest.items():
            if trip_id in on_card:
                result.on_clipper_card += 1
                continue
            values = _values(account_number, ride)
            old = existing.get(trip_id)
            touched.append(trip_id)
            if old is None:
                new_rows.append(values)
            elif old != values:
                changed.append(values)
                if old[1] != account_number:
                    result.moved += 1
                else:
                    result.updated += 1

        insert_rows(
            db,
            "raw_bankcard",
            ("user_id",) + _COLUMNS + ("first_seen", "last_seen"),
            [(user_id, *v, now, now) for v in new_rows],
        )
        sets = ", ".join(f"{c} = ?" for c in _COLUMNS[1:])
        for values in changed:
            db.execute(
                f"UPDATE raw_bankcard SET {sets}, last_seen = ?"
                " WHERE user_id = ? AND trip_id = ?",
                [*values[1:], now, user_id, values[0]],
            )
        for i in range(0, len(touched), _IN_CHUNK):
            part = touched[i : i + _IN_CHUNK]
            marks = ", ".join("?" * len(part))
            db.execute(
                "UPDATE raw_bankcard SET last_seen = ?"
                f" WHERE user_id = ? AND trip_id IN ({marks})",
                [now, user_id, *part],
            )
        db.execute(
            "UPDATE clipper_cards SET uploaded_at = ?"
            " WHERE account_number = ? AND user_id = ?",
            [now, account_number, user_id],
        )

    result.new = len(new_rows)
    return result


def _here(at: datetime) -> datetime:
    """A naive UTC time, in the Bay Area."""
    return at.replace(tzinfo=UTC).astimezone(LOCAL_TZ)


def _midnight(here: datetime) -> datetime:
    return here.replace(hour=0, minute=0, second=0, microsecond=0)


def month_start(now: datetime) -> datetime:
    """When this month began in the Bay Area. Naive UTC in and out."""
    first = _midnight(_here(now)).replace(day=1)
    return first.astimezone(UTC).replace(tzinfo=None)


def last_month(now: datetime) -> str:
    """The name of the month before this one. ``now`` is naive UTC."""
    return f"{_here(now).replace(day=1) - timedelta(days=1):%B}"


def no_rides_in(card: ClipperCard) -> str | None:
    """The month the rider said they had no rides in, if that's the latest news.

    Saying so counts as an upload the moment the next month began, a time no
    real upload has.
    """
    at = card.uploaded_at
    if card.kind != "bank" or at is None or at != month_start(at):
        return None
    return last_month(at)


def due_for_upload(cards: Sequence[ClipperCard], now: datetime) -> list[ClipperCard]:
    """Visible bank cards not uploaded since last month ended.

    Once a month starts in the Bay Area, last month's rides are all on
    Clipper's page, so a card whose last upload came before this month's first
    day is due (as is one never uploaded). ``now`` and ``uploaded_at`` are both
    naive UTC.
    """
    started = month_start(now)
    return [
        c
        for c in cards
        if c.kind == "bank"
        and not c.hidden
        and (c.uploaded_at is None or c.uploaded_at < started)
    ]
