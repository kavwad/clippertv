"""Dashboard queries. Every number comes from monthly_totals.

``monthly_totals`` is rebuilt from the raw tables after each import (see
``clippertv.derive``), so the web app only ever reads finished totals.
"""

from __future__ import annotations

from collections import defaultdict

from clippertv.data.domain import AggregateBucket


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


class QueryLayer:
    """Thin SQL layer over monthly_totals and boardings."""

    def __init__(self, conn):
        self.conn = conn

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
        if not account_numbers:
            return None
        ph = _placeholders(len(account_numbers))
        row = self.conn.execute(
            f"SELECT MAX(DATE(ts)) FROM boardings WHERE account_number IN ({ph})",
            account_numbers,
        ).fetchone()
        return row[0] if row and row[0] else None
