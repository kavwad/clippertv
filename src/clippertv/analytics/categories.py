"""Category collapsing: keep top N categories, fold rest into Other."""

from __future__ import annotations

from collections import defaultdict

from clippertv.data.domain import AggregateBucket

DEFAULT_MAX_CATEGORIES = 8


def collapse_categories(
    buckets: list[AggregateBucket],
    *,
    keep: list[str] | None = None,
    max_categories: int = DEFAULT_MAX_CATEGORIES,
) -> list[AggregateBucket]:
    """Collapse categories to `keep` list or top N, folding rest into Other."""
    keep_set = set(kept_categories(buckets, keep=keep, max_categories=max_categories))

    by_period: dict[str, list[AggregateBucket]] = defaultdict(list)
    for b in buckets:
        by_period[b.period].append(b)

    result = []
    for period, period_buckets in sorted(by_period.items()):
        other_count = 0
        other_journeys = 0
        other_fare = 0.0
        for b in period_buckets:
            if b.category in keep_set:
                result.append(b)
            else:
                other_count += b.count
                other_journeys += b.journeys
                other_fare += b.total_fare
        # A month can have spend with no boardings (a pass bought, say).
        if other_count or other_fare:
            result.append(
                AggregateBucket(
                    period=period,
                    category="Other",
                    count=other_count,
                    total_fare=other_fare,
                    journeys=other_journeys,
                )
            )
    return result


def kept_categories(
    buckets: list[AggregateBucket],
    *,
    keep: list[str] | None = None,
    max_categories: int = DEFAULT_MAX_CATEGORIES,
) -> list[str]:
    """The categories ``collapse_categories`` shows; the rest are "Other".

    "Other" always stands for at least two: one left over keeps its name.
    """
    if keep is None:
        return _top_categories(buckets, max_categories)
    return list(keep)


def _top_categories(buckets: list[AggregateBucket], n: int) -> list[str]:
    """Return top N categories by total count across all periods."""
    totals: dict[str, int] = defaultdict(int)
    for b in buckets:
        if b.category != "Unknown":
            totals[b.category] += b.count
    ranked = sorted(totals, key=lambda k: totals[k], reverse=True)
    return ranked if len(ranked) == n + 1 else ranked[:n]
