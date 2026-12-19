"""What transfers saved: free and reduced-fare boardings within a journey.

Clipper doesn't say what a transfer would have cost, so the full fare is taken
from the rider's own history: the nearest-in-time paid, non-transfer ride of
the same operator (and, for tap-out systems like BART, the same start and end
stops). A ride with no such fare to compare against counts for nothing.

A month where the operator also carried the rider for $0 outside a transfer
is a pass month: transfers then saved nothing over the pass, so they are left
out.
"""

from __future__ import annotations

from bisect import bisect_right
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime

from clippertv.data.domain import Ride

_CENT = 0.005


@dataclass(frozen=True)
class TransferSavings:
    free: int  # transfers that cost nothing
    reduced: int  # transfers that cost less than the full fare
    saved: float  # full fares minus what was paid

    @property
    def count(self) -> int:
        return self.free + self.reduced


def _key(r: Ride) -> tuple[str, ...]:
    """Rides that should cost the same: flat fares by operator, else by stops."""
    if r.end_location:
        return (r.operator, r.location or "", r.end_location)
    return (r.operator,)


def transfer_savings(rides: Sequence[Ride], start: date, end: date) -> TransferSavings:
    """Savings on transfers boarded from ``start`` up to (not including) ``end``.

    ``rides`` should reach back far enough before ``start`` to hold a full
    fare for each kind of ride (a year is plenty).
    """
    full: dict[tuple[str, ...], list[tuple[datetime, float]]] = defaultdict(list)
    pass_months: set[tuple[str, str]] = set()
    for r in sorted(rides, key=lambda r: r.ts):
        if r.transfer or r.source == "manual":
            continue
        if r.fare > _CENT:
            full[_key(r)].append((r.ts, r.fare))
        else:
            pass_months.add((r.operator, f"{r.ts:%Y-%m}"))

    free = reduced = 0
    saved = 0.0
    lo, hi = (
        datetime.combine(start, datetime.min.time()),
        datetime.combine(end, datetime.min.time()),
    )
    for r in rides:
        if not r.transfer or r.source == "manual" or not lo <= r.ts < hi:
            continue
        if (r.operator, f"{r.ts:%Y-%m}") in pass_months:
            continue
        fare = _nearest(full.get(_key(r), []), r.ts)
        if fare is None or fare - r.fare <= _CENT:
            continue
        saved += fare - r.fare
        if r.fare <= _CENT:
            free += 1
        else:
            reduced += 1
    return TransferSavings(free=free, reduced=reduced, saved=saved)


def _nearest(history: list[tuple[datetime, float]], ts: datetime) -> float | None:
    """The fare paid last before ``ts``, or the first after it if none."""
    if not history:
        return None
    i = bisect_right(history, (ts, float("inf")))
    return history[i - 1][1] if i else history[0][1]
