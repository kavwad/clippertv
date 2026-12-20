"""Which Muni lines a rider takes: top lines by year, and the collection.

Clipper names the line for most Muni rides since Dec 2025, and statements
named it before that, but not for every ride: counts cover the rides whose
line is known, and say how many that is.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime

from clippertv.derive.modes import MUNI_LINES, muni_line_name

# Not counted toward the collection: buses that stand in for a rail line, and
# the E, which isn't running.
_NOT_COLLECTED = {"KBUS", "LBUS", "MBUS", "NBUS", "TBUS", "E"}
COLLECTABLE = [code for code in MUNI_LINES if code not in _NOT_COLLECTED]
YEARS_SHOWN = 3


@dataclass(frozen=True)
class LineStat:
    code: str
    name: str
    total: int
    first: datetime
    by_year: dict[str, int] = field(default_factory=dict)


@dataclass(frozen=True)
class LineSummary:
    lines: list[LineStat]  # most ridden first
    years: list[str]  # the latest few years with a known line, oldest first
    known: int  # Muni rides whose line is known
    muni_total: int
    ridden: int  # collectable lines ridden
    collectable: int
    missing: list[tuple[str, str]]  # (code, name) of lines not ridden yet
    newest: LineStat  # the line first ridden most recently
    rarest: LineStat  # fewest rides; the more recent first ride on a tie


def top_line(rows: Iterable[tuple], period: str) -> tuple[str, str, int] | None:
    """(code, name, rides) of the line ridden most in a month (YYYY-MM)."""
    counts: dict[str, int] = {}
    for route, month, rides, _first in rows:
        code = (route or "").strip().upper()
        if month == period and muni_line_name(code):
            counts[code] = counts.get(code, 0) + rides
    if not counts:
        return None
    code = max(sorted(counts), key=lambda c: counts[c])
    return code, MUNI_LINES[code], counts[code]


def summarize(rows: Iterable[tuple]) -> LineSummary | None:
    """Rows of (route, month, rides, first ts) -> the rider's lines, or None.

    None when no Muni ride has a known line.
    """
    muni_total = 0
    totals: dict[str, int] = {}
    firsts: dict[str, str] = {}
    by_year: dict[str, dict[str, int]] = {}
    for route, month, rides, first in rows:
        year = month[:4]
        muni_total += rides
        code = (route or "").strip().upper()
        if muni_line_name(code) is None:
            continue
        totals[code] = totals.get(code, 0) + rides
        firsts[code] = min(firsts.get(code, first), first)
        years = by_year.setdefault(code, {})
        years[year] = years.get(year, 0) + rides
    if not totals:
        return None
    lines = sorted(
        (
            LineStat(
                code,
                MUNI_LINES[code],
                totals[code],
                datetime.fromisoformat(firsts[code]),
                by_year[code],
            )
            for code in totals
        ),
        key=lambda s: (-s.total, s.first),
    )
    years = sorted({y for s in lines for y in s.by_year})[-YEARS_SHOWN:]
    ridden = [c for c in COLLECTABLE if c in totals]
    return LineSummary(
        lines=lines,
        years=years,
        known=sum(totals.values()),
        muni_total=muni_total,
        ridden=len(ridden),
        collectable=len(COLLECTABLE),
        missing=[(c, MUNI_LINES[c]) for c in COLLECTABLE if c not in totals],
        newest=max(lines, key=lambda s: s.first),
        rarest=min(lines, key=lambda s: (s.total, -s.first.timestamp())),
    )
