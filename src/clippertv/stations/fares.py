"""Published fares over time: dated snapshots and lookups by ride date.

Feeds only carry today's prices, so history is kept as snapshots in
``data/fares.csv``. Each refresh compares a feed's fares with that system's
latest snapshot and adds a new snapshot only when a price changed, dated by
the feed's first service date. Agencies announce the real date (BART
raises fares on January 1), so check it and correct ``effective_from`` in
the CSV by hand; the refresh never rewrites an existing snapshot.

A ride before a system's first snapshot has no list fare: prices from a later
snapshot would be wrong for it.
"""

from __future__ import annotations

import bisect
from collections import defaultdict
from collections.abc import Iterable, Sequence
from datetime import date

from clippertv.stations.gtfs import Fare
from clippertv.stations.reference import ListFare

# Ways a Clipper charge can differ from the list fare and still be that fare:
# a BART high-value-discount purse pays 60/64 of face, and a transfer from
# another operator takes up to $2.85 off a BART fare.
HVD_RATE = 60 / 64
TRANSFER_CREDIT = 2.85


def snapshots(fares: Iterable[ListFare], system: str) -> dict[str, dict]:
    """effective_from -> {(from_id, to_id): price} for one system."""
    out: dict[str, dict[tuple[str, str], float]] = defaultdict(dict)
    for f in fares:
        if f.system == system:
            out[f.effective_from][(f.from_id, f.to_id)] = f.price
    return dict(out)


def add_snapshot(
    existing: Sequence[ListFare],
    system: str,
    effective_from: str,
    current: Iterable[Fare],
) -> tuple[list[ListFare], bool]:
    """``existing`` plus ``current`` as a new snapshot, if any price changed.

    Returns the fares and whether a snapshot was added.
    """
    prices = {(f.from_id, f.to_id): round(f.price, 2) for f in current}
    if not prices:
        return list(existing), False
    snaps = snapshots(existing, system)
    if snaps and snaps[max(snaps)] == prices:
        return list(existing), False
    if snaps and effective_from <= max(snaps):
        raise ValueError(
            f"{system}: new fares dated {effective_from}, not after the latest"
            f" snapshot ({max(snaps)}); fix the dates in fares.csv first"
        )
    added = [
        ListFare(system, effective_from, a, b, price)
        for (a, b), price in sorted(prices.items())
    ]
    return list(existing) + added, True


class FareTable:
    """Look up the published fare for a ride on a given day."""

    def __init__(self, fares: Iterable[ListFare]) -> None:
        by_pair: dict[tuple[str, str], list[tuple[str, float]]] = defaultdict(list)
        for f in fares:
            by_pair[(f.from_id, f.to_id)].append((f.effective_from, f.price))
        self._by_pair = {k: sorted(v) for k, v in by_pair.items()}
        # A snapshot that dropped a pair (a closed station) must not leave
        # the pair priced at its old fare forever.
        self._snapshot_dates: dict[str, list[str]] = defaultdict(list)
        for f in fares:
            prefix = f.from_id.split(":")[0]
            if f.effective_from not in self._snapshot_dates[prefix]:
                self._snapshot_dates[prefix].append(f.effective_from)
        for dates in self._snapshot_dates.values():
            dates.sort()

    def price(self, from_id: str | None, to_id: str | None, day: date) -> float | None:
        if from_id is None or to_id is None:
            return None
        history = self._by_pair.get((from_id, to_id))
        if not history:
            return None
        when = day.isoformat()
        dates = self._snapshot_dates[from_id.split(":")[0]]
        i = bisect.bisect_right(dates, when)
        if i == 0:
            return None  # before the first snapshot
        current = dates[i - 1]
        for effective_from, price in reversed(history):
            if effective_from <= when:
                return price if effective_from == current else None
        return None


def charged_matches(charged: float, listed: float) -> bool:
    """Whether a Clipper charge is the list fare, allowing for the BART
    high-value-discount purse and the transfer credit."""
    candidates = (
        listed,
        listed * HVD_RATE,
        max(listed - TRANSFER_CREDIT, 0.0),
        max(listed - TRANSFER_CREDIT, 0.0) * HVD_RATE,
    )
    return any(abs(charged - c) < 0.011 for c in candidates)
