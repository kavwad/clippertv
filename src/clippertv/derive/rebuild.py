"""Rebuild the derived tables from the raw ones, in one transaction.

Runs after every ingest and backfill, never from a web request, so the
dashboard reads either the old totals or the new ones, never a half-written
mix.

    uv run clippertv-rebuild
"""

from __future__ import annotations

import logging
import sys
from datetime import UTC, date, datetime

from clippertv.data.db import Database, insert_rows
from clippertv.derive.build import (
    Built,
    CsvRow,
    ManualRow,
    MonthlyRow,
    StatementRow,
    build,
)

log = logging.getLogger(__name__)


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


def load(db: Database) -> Built:
    """Read every raw table and build the derived rows (no writes)."""
    csv_rows = [
        CsvRow(r[0], r[1], _ts(r[2]), _ts(r[3]) if r[3] else None, *r[4:])
        for r in db.execute(
            "SELECT trip_id, account_number, start_datetime, end_datetime,"
            " start_location,"
            " end_location, fare, operator, pass_type FROM raw_csv"
            " WHERE start_datetime IS NOT NULL"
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
    return build(
        csv_rows=csv_rows,
        statement_rows=statement_rows,
        monthly_rows=monthly_rows,
        manual_rows=manual_rows,
        owners=_owners(db),
    )


def rebuild(db: Database) -> Built:
    """Replace boardings, purchases and monthly_totals from the raw tables."""
    with db.transaction():
        # Read inside the transaction, so what is written matches what was read.
        built = load(db)
        for table in ("boardings", "purchases", "monthly_totals"):
            db.execute(f"DELETE FROM {table}")
        insert_rows(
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
                )
                for b in built.boardings
            ],
        )
        insert_rows(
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
        insert_rows(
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
    log.info(
        "Rebuilt %d boardings, %d purchases, %d monthly rows",
        len(built.boardings),
        len(built.purchases),
        len(built.totals),
    )
    return built


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    from clippertv.data.db import get_database

    rebuild(get_database())
    return 0


if __name__ == "__main__":
    sys.exit(main())
