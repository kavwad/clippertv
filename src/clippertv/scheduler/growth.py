"""Limits ClipperTV will outgrow, each paged once, while there's time to act.

Checked after the daily ingest. Nothing here is broken when it pages: a number
has come close to a point where the design, or a plan we're on, stops working.
Each limit pages the on-call once (``growth_pages`` remembers), so raising one
here also needs a new ``name`` for it to page again.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from clippertv import logs
from clippertv.data.db import Database


@dataclass(frozen=True)
class Limit:
    name: str
    at: float  # page once the number reaches this
    sql: str
    why: str


LIMITS = (
    Limit(
        "friends-25",
        25,
        """
        SELECT MAX(n) FROM (
            SELECT COUNT(*) AS n FROM (
                SELECT inviter_user_id AS u FROM comparison_shares
                WHERE status = 'accepted'
                UNION ALL
                SELECT invitee_user_id FROM comparison_shares
                WHERE status = 'accepted'
            ) GROUP BY u
        )
        """,
        "Someone has this many friends. The Race tab lists every one and draws a"
        " line each: check that the standings aren't too long and the chart still"
        " reads.",
    ),
    Limit(
        "riders-40",
        40,
        "SELECT COUNT(*) FROM users",
        "This many people have signed in. Cloudflare Access is free for 50"
        " people, and turns new ones away after that. Pay for seats, remove"
        " people who left, or move sign-in.",
    ),
    Limit(
        # Was 30, spent on 2026-12-30: that run re-asked for everyone's history
        # and read their orders for the first time. Up to 15 minutes of any run
        # go to old history (GAP_SECONDS in service.py), so 40 means the rest of
        # it has grown.
        "ingest-minutes-40",
        40,
        """
        SELECT (julianday(finished_at) - julianday(started_at)) * 1440
        FROM ingest_runs
        WHERE status != 'crashed' AND finished_at IS NOT NULL
          AND trigger IN ('daily', 'weekly')
        ORDER BY id DESC LIMIT 1
        """,
        "The last morning import took this many minutes, and Modal stops it at"
        " 60. It fetches riders one at a time: split it up, or raise the limit.",
    ),
    Limit(
        "first-import-minutes-20",
        20,
        """
        SELECT (julianday(finished_at) - julianday(started_at)) * 1440
        FROM ingest_runs
        WHERE status != 'crashed' AND finished_at IS NOT NULL
          AND trigger = 'first import'
        ORDER BY id DESC LIMIT 1
        """,
        "The last new rider's first import took this many minutes, and Modal"
        " stops it at 30. It rebuilds everyone's totals several times along the"
        " way, so it slows down as rides add up: rebuild one rider at a time.",
    ),
)


def check_growth(db: Database) -> list[str]:
    """Page about limits newly reached; returns their names. Never raises.

    One ``growth.check`` event with every number. Call it outside any other
    event, so the page is about growth alone.
    """
    reached: list[tuple[Limit, float]] = []
    try:
        with logs.event("growth.check") as ev:
            rows = db.execute("SELECT name FROM growth_pages").fetchall()
            paged = {name for (name,) in rows}
            numbers: dict[str, float] = {}
            for limit in LIMITS:
                row = db.execute(limit.sql).fetchone()
                numbers[limit.name] = round(float((row and row[0]) or 0), 1)
                if numbers[limit.name] >= limit.at and limit.name not in paged:
                    reached.append((limit, numbers[limit.name]))
            ev["numbers"] = numbers
            if reached:
                now = datetime.now(UTC).isoformat(timespec="seconds")
                with db.transaction():
                    for limit, value in reached:
                        db.execute(
                            "INSERT INTO growth_pages (name, paged_at, value)"
                            " VALUES (?, ?, ?)",
                            [limit.name, now, value],
                        )
                ev["limits"] = [
                    {"name": limit.name, "value": value, "why": limit.why}
                    for limit, value in reached
                ]
                ev["note"] = "Nothing is broken: this is a heads-up to plan for."
                logs.error("growth.limit", names=[limit.name for limit, _ in reached])
    except Exception:
        # The event above has the traceback and has paged; the import is done.
        return []
    return [limit.name for limit, _ in reached]
