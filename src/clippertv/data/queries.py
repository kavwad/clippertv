"""Dashboard queries over the derived tables.

Charts and tables read ``monthly_totals``. The rides feed and month-to-date
numbers read ``boardings`` and ``purchases``, which sum to the same totals.
All three are rebuilt from the raw tables after each import (see
``clippertv.derive``), so the web app only ever reads finished rows.
"""

from __future__ import annotations

import functools
import threading
from collections import OrderedDict, defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from clippertv.data.domain import AggregateBucket, Purchase, Ride
from clippertv.derive.modes import FERRIES, FERRY


def _placeholders(n: int) -> str:
    return ", ".join(["?"] * n)


def to_yearly(buckets: list[AggregateBucket]) -> list[AggregateBucket]:
    """Sum monthly buckets ('2026-03') into yearly ones ('2026')."""
    sums: dict[tuple[str, str], list[float]] = defaultdict(lambda: [0, 0, 0.0])
    for b in buckets:
        s = sums[(b.period[:4], b.category)]
        s[0] += b.count
        s[1] += b.journeys
        s[2] += b.total_fare
    return [
        AggregateBucket(
            period=period,
            category=category,
            count=int(s[0]),
            total_fare=s[2],
            journeys=int(s[1]),
        )
        for (period, category), s in sorted(sums.items())
    ]


@dataclass(frozen=True)
class Freshness:
    """How current a rider's data is (``QueryLayer.freshness``).

    ``as_of`` is the last successful fetch from Clipper (or, for a rider with
    only bank cards, their oldest upload), and ``newest_ride`` the ISO date of
    the latest ride from that same source (``newest_transit_ride``: from
    Clipper or a bank card; ``newest_bike_ride``: from Lyft Bike).
    ``version`` changes whenever the rider's totals or fetch stamps do, so an
    open dashboard can tell it has new data.
    ``pending`` is a bank-card upload newer than the last rebuild: its rides
    aren't in the totals yet. ``rebuilt`` numbers the last rebuild of the
    derived tables (any rider's), which is all that changes what they hold.
    """

    most_recent_date: str | None
    as_of: datetime | None
    version: str
    pending: bool
    rebuilt: int = 0
    newest_ride: str | None = None
    newest_transit_ride: str | None = None
    newest_bike_ride: str | None = None


@dataclass(frozen=True)
class RideFilter:
    """Which boardings to list. Dates are inclusive start, exclusive end.

    ``modes`` keeps only those modes; ``exclude_modes`` drops them (the chart's
    "Other" is every mode it doesn't show). ``location`` matches a boarding's
    start or end stop; ``line`` is (operator, line code), ``trip`` two station
    ids taken in either direction.
    """

    start: date | None = None
    end: date | None = None
    modes: Sequence[str] = ()
    exclude_modes: Sequence[str] = ()
    location: str | None = None
    operator: str | None = None
    station: str | None = None
    line: tuple[str, str] | None = None
    trip: tuple[str, str] | None = None

    def where(self, alias: str = "") -> tuple[str, list]:
        """SQL conditions (joined with AND, leading ' AND ') and their params."""
        col = f"{alias}." if alias else ""
        sql: list[str] = []
        params: list = []
        if self.start:
            sql.append(f"{col}ts >= ?")
            params.append(self.start.isoformat())
        if self.end:
            sql.append(f"{col}ts < ?")
            params.append(self.end.isoformat())
        if self.modes:
            sql.append(f"{col}mode IN ({_placeholders(len(self.modes))})")
            params.extend(self.modes)
        if self.exclude_modes:
            sql.append(f"{col}mode NOT IN ({_placeholders(len(self.exclude_modes))})")
            params.extend(self.exclude_modes)
        if self.location:
            sql.append(f"({col}location = ? OR {col}end_location = ?)")
            params.extend([self.location, self.location])
        if self.operator == FERRY:
            sql.append(f"{col}operator IN ({_placeholders(len(FERRIES))})")
            params.extend(FERRIES)
        elif self.operator:
            sql.append(f"{col}operator = ?")
            params.append(self.operator)
        if self.station:
            sql.append(f"({col}station_id = ? OR {col}end_station_id = ?)")
            params.extend([self.station, self.station])
        if self.line:
            sql.append(f"{col}operator = ? AND {col}route = ?")
            params.extend(self.line)
        if self.trip:
            a, b = self.trip
            sql.append(
                f"(({col}station_id = ? AND {col}end_station_id = ?)"
                f" OR ({col}station_id = ? AND {col}end_station_id = ?))"
            )
            params.extend([a, b, b, a])
        return "".join(f" AND {c}" for c in sql), params


class QueryLayer:
    """Thin SQL layer over monthly_totals and boardings."""

    def __init__(self, conn):
        self.conn = conn
        self._memo = _Memo()

    def snapshot(self, rebuilt: int) -> QueryLayer:
        """These queries, remembered for as long as the derived tables last.

        The derived tables change only in a rebuild, so reads made after the
        same one (``Freshness.rebuilt``) give the same rows, and repeat page
        loads skip the round trips to the database. ``freshness`` is never
        remembered: it reads fetch stamps outside the derived tables.
        """
        return _Snapshot(self, rebuilt)

    def rebuilt(self) -> int:
        """Which rebuild the derived tables are at (see ``snapshot``)."""
        row = self.conn.execute("SELECT MAX(id) FROM rebuild_log").fetchone()
        return int(row[0] or 0) if row else 0

    def first_period(self, account_numbers: list[str]) -> str | None:
        """The earliest month (YYYY-MM) with totals for these cards, if any."""
        if not account_numbers:
            return None
        ph = _placeholders(len(account_numbers))
        row = self.conn.execute(
            f"SELECT MIN(period) FROM monthly_totals WHERE account_number IN ({ph})",
            account_numbers,
        ).fetchone()
        return row[0] if row else None

    def monthly_by_category(self, account_numbers: list[str]) -> list[AggregateBucket]:
        """Per month and category: boardings, journeys and spend.

        Spend is fares plus passes plus statement adjustments.
        """
        if not account_numbers:
            return []
        ph = _placeholders(len(account_numbers))
        rows = self.conn.execute(
            f"""
            SELECT period, category, SUM(boardings), SUM(journeys),
                   SUM(fares + passes + adjustments)
            FROM monthly_totals
            WHERE account_number IN ({ph})
            GROUP BY period, category
            ORDER BY period, category
            """,
            account_numbers,
        ).fetchall()
        return [
            AggregateBucket(
                period=r[0],
                category=r[1],
                count=r[2],
                total_fare=r[4],
                journeys=r[3],
            )
            for r in rows
        ]

    def monthly_trip_counts(self, account_numbers: list[str]) -> list[tuple[str, int]]:
        """Boardings per month, all categories together (comparison chart)."""
        if not account_numbers:
            return []
        ph = _placeholders(len(account_numbers))
        rows = self.conn.execute(
            f"""
            SELECT period, SUM(boardings) FROM monthly_totals
            WHERE account_number IN ({ph})
            GROUP BY period ORDER BY period
            """,
            account_numbers,
        ).fetchall()
        return [(r[0], r[1]) for r in rows]

    def most_recent_date(self, account_numbers: list[str]) -> str | None:
        """ISO date of the latest boarding."""
        return self.freshness(account_numbers).most_recent_date

    def data_as_of(self, account_numbers: list[str]) -> datetime | None:
        """When Clipper's ride history for these cards was last fetched (UTC).

        See ``Freshness.as_of``.
        """
        return self.freshness(account_numbers).as_of

    def freshness(self, account_numbers: list[str]) -> Freshness:
        """How current these cards' data is, in one round trip to the database.

        The daily import stamps ``users.last_fetched_at`` on each successful
        fetch, rides or not; with several owners, the oldest stamp counts.
        Cards whose owner has never been stamped fall back to the newest
        ``raw_csv.last_seen``, which every import touches on the rows it
        downloads. A bank card's last upload, often weeks old, counts only
        for riders with nothing fetched from Clipper: otherwise it would hold
        back the date for every other card. The dashboard asks for a new
        upload once a month ends (``due_for_upload``).
        """
        if not account_numbers:
            return Freshness(None, None, "", pending=False, rebuilt=self.rebuilt())
        ph = _placeholders(len(account_numbers))
        row = self.conn.execute(
            f"""
            SELECT
              (SELECT MAX(DATE(ts)) FROM boardings
               WHERE account_number IN ({ph})),
              (SELECT MIN(u.last_fetched_at)
               FROM clipper_cards c JOIN users u ON u.id = c.user_id
               WHERE c.account_number IN ({ph}) AND c.kind = 'clipper'
                 AND u.last_fetched_at IS NOT NULL),
              (SELECT MAX(last_seen) FROM raw_csv
               WHERE account_number IN ({ph})),
              (SELECT MIN(uploaded_at) FROM clipper_cards
               WHERE account_number IN ({ph}) AND kind = 'bank'
                 AND uploaded_at IS NOT NULL),
              (SELECT COUNT(*) || ':' || COALESCE(SUM(boardings), 0) || ':'
                      || ROUND(COALESCE(SUM(fares + passes + adjustments), 0), 2)
               FROM monthly_totals WHERE account_number IN ({ph})),
              EXISTS (
                SELECT 1 FROM clipper_cards
                WHERE account_number IN ({ph}) AND kind = 'bank'
                  AND uploaded_at IS NOT NULL
                  AND datetime(uploaded_at) > COALESCE(
                    (SELECT datetime(MAX(finished_at)) FROM rebuild_log), '')
              ),
              (SELECT COALESCE(MAX(id), 0) FROM rebuild_log),
              (SELECT MAX(DATE(ts)) FROM boardings
               WHERE account_number IN ({ph}) AND account_number NOT IN (
                 SELECT account_number FROM clipper_cards
                 WHERE kind IN ('bank', 'lyft'))),
              (SELECT MAX(DATE(ts)) FROM boardings
               WHERE account_number IN ({ph}) AND account_number IN (
                 SELECT account_number FROM clipper_cards WHERE kind = 'bank')),
              (SELECT MAX(DATE(ts)) FROM boardings
               WHERE account_number IN ({ph}) AND account_number IN (
                 SELECT account_number FROM clipper_cards WHERE kind = 'lyft'))
            """,
            account_numbers * 9,
        ).fetchone()
        recent, fetched, last_seen, uploaded, totals, pending, rebuilt = row[:7]
        clipper_ride, bank_ride, bike_ride = row[7:]
        clipper_raw = fetched or last_seen
        as_of_raw = clipper_raw or uploaded
        as_of = datetime.fromisoformat(as_of_raw) if as_of_raw else None
        version = f"{totals}|{clipper_raw or ''}|{uploaded or ''}"
        return Freshness(
            recent or None,
            as_of,
            version,
            pending=bool(pending),
            rebuilt=int(rebuilt or 0),
            newest_ride=(clipper_ride if clipper_raw else bank_ride) or None,
            newest_transit_ride=max(clipper_ride or "", bank_ride or "") or None,
            newest_bike_ride=bike_ride or None,
        )

    def totals_between(
        self, account_numbers: list[str], start: date, end: date
    ) -> tuple[int, float]:
        """Boardings and spend from ``start`` up to (not including) ``end``.

        Spend is fares plus passes and adjustments bought in the range, the
        same sum ``monthly_totals`` keeps per month.
        """
        return self.totals_for_spans(account_numbers, [(start, end)])[0]

    def totals_for_spans(
        self, account_numbers: list[str], spans: Sequence[tuple[date, date]]
    ) -> list[tuple[int, float]]:
        """``totals_between`` for several spans, in one round trip."""
        return self.totals_by_group([(account_numbers, *span) for span in spans])

    def totals_by_group(
        self, groups: Sequence[tuple[list[str], date, date]]
    ) -> list[tuple[int, float]]:
        """``totals_between`` for several (accounts, start, end), in one round trip."""
        parts: list[str] = []
        params: list[str] = []
        for accounts, start, end in groups:
            ph = _placeholders(len(accounts))
            cond = f"account_number IN ({ph}) AND ts >= ? AND ts < ?"
            parts.append(
                f"""
            (SELECT COUNT(*) FROM boardings WHERE {cond}),
            (SELECT COALESCE(SUM(fare), 0) FROM boardings WHERE {cond}),
            (SELECT COALESCE(SUM(amount), 0) FROM purchases
             WHERE {cond} AND kind IN ('pass', 'adjustment'))"""
            )
            params += [*accounts, start.isoformat(), end.isoformat()] * 3
        if not parts:
            return []
        row = self.conn.execute("SELECT " + ",".join(parts), params).fetchone()
        return [
            (int(row[i]), float(row[i + 1]) + float(row[i + 2]))
            for i in range(0, 3 * len(parts), 3)
        ]

    def rides(
        self,
        account_numbers: list[str],
        where: RideFilter | None = None,
        *,
        before: tuple[str, int] | None = None,
        limit: int = 25,
    ) -> list[Ride]:
        """Boardings newest first, ``limit`` at a time.

        ``before`` is the (ts, id) of the last ride of the previous page. A
        boarding is a transfer when it is not the first of its journey; that
        is worked out over all of the cards' rides, before any filter.
        """
        if not account_numbers:
            return []
        ph = _placeholders(len(account_numbers))
        cond, params = (where or RideFilter()).where("b")
        if before:
            cond += " AND (b.ts < ? OR (b.ts = ? AND b.id < ?))"
            params += [before[0], before[0], before[1]]
        rows = self.conn.execute(
            f"""
            WITH ordered AS (
                SELECT id, ROW_NUMBER() OVER (
                    PARTITION BY journey ORDER BY ts, id
                ) AS leg, ROW_NUMBER() OVER (
                    PARTITION BY journey, operator ORDER BY ts, id
                ) AS operator_leg
                FROM boardings WHERE account_number IN ({ph})
            )
            SELECT b.id, b.account_number, b.ts, b.operator, b.mode,
                   b.location, b.end_location, b.route, b.fare, b.source,
                   b.journey, o.leg > 1, o.operator_leg > 1, b.fare_estimated
            FROM boardings b JOIN ordered o ON o.id = b.id
            WHERE 1 = 1{cond}
            ORDER BY b.ts DESC, b.id DESC
            LIMIT ?
            """,
            [*account_numbers, *params, limit],
        ).fetchall()
        return [
            Ride(
                id=r[0],
                account_number=r[1],
                ts=datetime.fromisoformat(r[2]),
                operator=r[3],
                mode=r[4],
                location=r[5],
                end_location=r[6],
                route=r[7],
                fare=r[8],
                source=r[9],
                journey=r[10],
                transfer=bool(r[11]),
                operator_seen=bool(r[12]),
                fare_estimated=bool(r[13]),
            )
            for r in rows
        ]

    def ride_totals(
        self, account_numbers: list[str], where: RideFilter
    ) -> tuple[int, float]:
        """How many boardings match, and their fares (passes not included)."""
        if not account_numbers:
            return 0, 0.0
        ph = _placeholders(len(account_numbers))
        cond, params = where.where()
        count, fares = self.conn.execute(
            f"""
            SELECT COUNT(*), COALESCE(SUM(fare), 0) FROM boardings
            WHERE account_number IN ({ph}){cond}
            """,
            [*account_numbers, *params],
        ).fetchone()
        return int(count), float(fares)

    def ride_stops(self, account_numbers: list[str]) -> list[str]:
        """Every stop the cards started or ended a ride at, most used first."""
        if not account_numbers:
            return []
        ph = _placeholders(len(account_numbers))
        rows = self.conn.execute(
            f"""
            SELECT stop FROM (
                SELECT location AS stop FROM boardings
                WHERE account_number IN ({ph})
                UNION ALL
                SELECT end_location FROM boardings
                WHERE account_number IN ({ph})
            )
            WHERE stop IS NOT NULL AND TRIM(stop) != ''
            GROUP BY stop
            ORDER BY COUNT(*) DESC, stop
            """,
            [*account_numbers, *account_numbers],
        ).fetchall()
        return [r[0] for r in rows]

    def route_counts(self, account_numbers: list[str]) -> list[tuple]:
        """Boardings counted by operator, mode, route, stations and month.

        Rows are (operator, mode, route, station, end station, YYYY-MM,
        rides, first ride's ts), every boarding included, so the caller can
        say how many have a known route.
        """
        if not account_numbers:
            return []
        ph = _placeholders(len(account_numbers))
        rows = self.conn.execute(
            f"""
            SELECT operator, mode, route, station_id, end_station_id,
                   SUBSTR(ts, 1, 7), COUNT(*), MIN(ts)
            FROM boardings WHERE account_number IN ({ph})
            GROUP BY operator, mode, route, station_id, end_station_id,
                     SUBSTR(ts, 1, 7)
            """,
            account_numbers,
        ).fetchall()
        return [tuple(r) for r in rows]

    def ride_days(self, account_numbers: list[str]) -> list[date]:
        """The days with a boarding, oldest first.

        Hand-entered rides are left out: many carry a placeholder date (the
        first of the month) rather than the day they were taken.
        """
        if not account_numbers:
            return []
        ph = _placeholders(len(account_numbers))
        rows = self.conn.execute(
            f"""
            SELECT DISTINCT SUBSTR(ts, 1, 10) FROM boardings
            WHERE account_number IN ({ph}) AND source != 'manual'
            ORDER BY 1
            """,
            account_numbers,
        ).fetchall()
        return [date.fromisoformat(r[0]) for r in rows]

    def purchases(
        self, account_numbers: list[str], start: date, end: date
    ) -> list[Purchase]:
        """Passes and statement adjustments bought in a date range, oldest first.

        Reloads are left out: they fund fares that are already counted.
        """
        if not account_numbers:
            return []
        ph = _placeholders(len(account_numbers))
        rows = self.conn.execute(
            f"""
            SELECT account_number, ts, kind, product, amount, category
            FROM purchases
            WHERE account_number IN ({ph}) AND ts >= ? AND ts < ?
              AND kind IN ('pass', 'adjustment')
            ORDER BY ts, id
            """,
            [*account_numbers, start.isoformat(), end.isoformat()],
        ).fetchall()
        return [
            Purchase(
                account_number=r[0],
                ts=datetime.fromisoformat(r[1]),
                kind=r[2],
                product=r[3],
                amount=r[4],
                category=r[5],
            )
            for r in rows
        ]


class _Memo:
    """A small thread-safe store of query results, oldest dropped first."""

    def __init__(self, size: int = 512) -> None:
        self._size = size
        self._items: OrderedDict[tuple, Any] = OrderedDict()
        self._lock = threading.Lock()

    def get(self, key: tuple, compute: Callable[[], Any]) -> Any:
        with self._lock:
            if key in self._items:
                self._items.move_to_end(key)
                return self._items[key]
        value = compute()
        with self._lock:
            self._items[key] = value
            while len(self._items) > self._size:
                self._items.popitem(last=False)
        return value


# Reads of the derived tables only; ``freshness`` and ``rebuilt`` stay live.
_REMEMBERED = (
    "first_period",
    "monthly_by_category",
    "monthly_trip_counts",
    "totals_by_group",
    "rides",
    "ride_totals",
    "ride_stops",
    "route_counts",
    "ride_days",
    "purchases",
)


def _remembered(name: str) -> Callable:
    method = getattr(QueryLayer, name)

    @functools.wraps(method)
    def wrapper(self: _Snapshot, *args: Any, **kwargs: Any) -> Any:
        key = (self._rebuilt, name, repr(args), repr(sorted(kwargs.items())))
        value = self._memo.get(key, lambda: method(self, *args, **kwargs))
        # Callers get their own list; the rows in it are immutable.
        return list(value) if isinstance(value, list) else value

    return wrapper


class _Snapshot(QueryLayer):
    """A QueryLayer whose derived-table reads are remembered per rebuild."""

    def __init__(self, parent: QueryLayer, rebuilt: int) -> None:
        self.conn = parent.conn
        self._memo = parent._memo
        self._rebuilt = rebuilt


for _name in _REMEMBERED:
    setattr(_Snapshot, _name, _remembered(_name))
