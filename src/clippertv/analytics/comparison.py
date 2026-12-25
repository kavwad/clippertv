"""Cross-rider comparison alignment. Months are 'YYYY-MM' strings."""

from __future__ import annotations

Span = tuple[str, str]


def rider_span(counts: list[tuple[str, int]], through: str | None) -> Span | None:
    """The first and last month a rider's data covers, or None without rides.

    It starts with their first ride and runs to their last one, or to
    ``through``, the last month known to be covered, if that is later: a month
    with no rides is a real zero until then, and unknown after.
    """
    ridden = [period for period, count in counts if count]
    if not ridden:
        return None
    return min(ridden), max(*ridden, through or "")


def viewer_window(own: Span | None, other: Span | None) -> Span | None:
    """The months to compare a viewer over in one race.

    ``own`` is what the viewer's data covers in this race and ``other`` in the
    other one (transit, Lyft Bike). A race starts with the viewer's first ride
    in it, but stays open as long as any of their data is current. Someone
    with no rides in this race gets their other one's months.
    """
    if own and other:
        return own[0], max(own[1], other[1])
    return own or other


def align_riders(
    rider_counts: dict[str, list[tuple[str, int]]],
    *,
    through: dict[str, str | None] | None = None,
    window: Span | None = None,
) -> tuple[list[str], dict[str, list[int | None]]]:
    """Put riders on one run of months, cut to ``window``.

    Returns the months, and each rider's count per month: zero for a month
    without rides inside what their data covers (``rider_span``), None outside
    it. A rider with nothing in the window is left out.
    """
    spans: dict[str, Span] = {}
    for name, counts in rider_counts.items():
        span = rider_span(counts, (through or {}).get(name))
        if span and window:
            span = max(span[0], window[0]), min(span[1], window[1])
        if span and span[0] <= span[1]:
            spans[name] = span
    if not spans:
        return [], {}

    periods = _months(
        min(s[0] for s in spans.values()), max(s[1] for s in spans.values())
    )
    series: dict[str, list[int | None]] = {}
    for name, (first, last) in spans.items():
        by_month = dict(rider_counts[name])
        series[name] = [
            by_month.get(p, 0) if first <= p <= last else None for p in periods
        ]
    return periods, series


def _months(first: str, last: str) -> list[str]:
    """Every month from ``first`` to ``last``, both included."""
    year, month = map(int, first.split("-"))
    months = [first]
    while months[-1] < last:
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
        months.append(f"{year:04d}-{month:02d}")
    return months
