"""Estimated cost of a Lyft Bike ride that has no receipt.

The Lyft data download has every ride's unlock and drop-off times but no
price. A ride with no receipt is priced as an ebike ride:

    per-minute rate x (started minutes + whole minutes it was reserved),
    plus any unlock fee, plus SF sales tax

Receipts bill every started minute (an unlock at 23:14:11 and drop-off at
23:19:12 is "6 min"), but only the full minutes of a reservation. The rate is
the rider's own, from their receipt nearest in time under the same price list,
when they have one; otherwise the published rate below, for a member unless
their receipts or Settings say they weren't one (``derive/build.py``).
Classic bikes (free for members' first 45 minutes), caps, parking fees and
Lyft Pass credits aren't knowable from the download, so an estimate can be
off: boardings mark it (``fare_estimated``).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, datetime

SF_SALES_TAX = 0.08625


@dataclass(frozen=True)
class BikeRate:
    per_minute: float
    unlock: float = 0.0


# (effective_from, member ebike rate), oldest first. From Lyft's Bay Wheels
# service log and press: $0.15 from Dec 19, 2019; $0.20 from Dec 2020; back to
# $0.15 from Nov 2023. The 2026 and 2027 changes are dated by Lyft's emails to
# members. The first rate also prices rides older than the table.
MEMBER_EBIKE = [
    (date(2019, 12, 19), BikeRate(0.15)),
    (date(2020, 12, 1), BikeRate(0.20)),
    (date(2023, 11, 1), BikeRate(0.15)),
    (date(2026, 1, 20), BikeRate(0.17)),
    (date(2027, 1, 21), BikeRate(0.18)),
]

# The same for everyone else. Members' receipts say what they saved against
# these prices, which dates the 2024 and 2026 changes to within weeks; the
# three before that are only known to within months.
NON_MEMBER_EBIKE = [
    (date(2019, 12, 19), BikeRate(0.20, unlock=2.00)),
    (date(2021, 4, 1), BikeRate(0.20, unlock=3.00)),
    (date(2021, 9, 1), BikeRate(0.30, unlock=3.00)),
    (date(2022, 6, 1), BikeRate(0.30, unlock=3.49)),
    (date(2024, 4, 1), BikeRate(0.30, unlock=3.99)),
    (date(2026, 1, 20), BikeRate(0.49, unlock=1.00)),
]


def published_rate(day: date, member: bool = True) -> BikeRate:
    rates = MEMBER_EBIKE if member else NON_MEMBER_EBIKE
    rate = rates[0][1]
    for start, r in rates:
        if day >= start:
            rate = r
    return rate


def minutes_billed(start: datetime, end: datetime | None) -> int:
    """Started minutes between unlock and drop-off (0 with no drop-off)."""
    if end is None or end <= start:
        return 0
    return math.ceil((end - start).total_seconds() / 60)


def minutes_held(reserved: datetime | None, start: datetime) -> int:
    """Full minutes between reserving a bike and unlocking it."""
    if reserved is None or reserved >= start:
        return 0
    return int((start - reserved).total_seconds() // 60)


def estimate(
    start: datetime,
    end: datetime | None,
    rate: BikeRate,
    reserved: datetime | None = None,
) -> float:
    minutes = minutes_billed(start, end)
    if minutes == 0:
        return 0.0
    minutes += minutes_held(reserved, start)
    subtotal = rate.unlock + rate.per_minute * minutes
    return round(subtotal * (1 + SF_SALES_TAX), 2)
