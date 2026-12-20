"""Estimated cost of a Lyft Bike ride that has no receipt.

The Lyft data download has every ride's unlock and drop-off times but no
price. A ride with no receipt is priced as an ebike ride for a member:

    per-minute rate x started minutes, plus any unlock fee, plus SF sales tax

Receipts bill every started minute (an unlock at 23:14:11 and drop-off at
23:19:12 is "6 min"). The rate is the rider's own, from their receipt nearest
in time, when they have one; otherwise the published member rate below.
Classic bikes (free for members' first 45 minutes), non-member prices, caps,
parking fees and Lyft Pass credits aren't knowable from the download, so an
estimate can be off: boardings mark it (``fare_estimated``).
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
# $0.15 from Nov 2023. Our own receipts show $0.15 through Aug 2025 and $0.17
# from Jun 2026; the exact day of that change isn't published, so Jan 1, 2026
# is a guess. The first rate also prices rides older than the table.
MEMBER_EBIKE = [
    (date(2019, 12, 19), BikeRate(0.15)),
    (date(2020, 12, 1), BikeRate(0.20)),
    (date(2023, 11, 1), BikeRate(0.15)),
    (date(2026, 1, 1), BikeRate(0.17)),
]


def published_rate(day: date) -> BikeRate:
    rate = MEMBER_EBIKE[0][1]
    for start, r in MEMBER_EBIKE:
        if day >= start:
            rate = r
    return rate


def minutes_billed(start: datetime, end: datetime | None) -> int:
    """Started minutes between unlock and drop-off (0 with no drop-off)."""
    if end is None or end <= start:
        return 0
    return math.ceil((end - start).total_seconds() / 60)


def estimate(start: datetime, end: datetime | None, rate: BikeRate) -> float:
    minutes = minutes_billed(start, end)
    if minutes == 0:
        return 0.0
    subtotal = rate.unlock + rate.per_minute * minutes
    return round(subtotal * (1 + SF_SALES_TAX), 2)
