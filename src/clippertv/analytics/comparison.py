"""Which months a chart covers, and lining riders up on them.

Months are 'YYYY-MM' strings, which sort in order. Charts show only complete
months: a month still under way, or cut short by the last fetch, would look
like a drop.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date, timedelta

Span = tuple[str, str]


def full_months(
    active: Iterable[str], fetched: date | None, today: date
) -> Span | None:
    """The first and last complete month someone's data covers, if any.

    It starts with their first ``active`` month. ``fetched`` is the day their
    rides were last brought in, so every month before that day's is complete,
    rides or not, and that month itself isn't. Without it, all we know is the
    last active month. The current month never counts.
    """
    months = sorted(active)
    if not months:
        return None
    last = months[-1]
    if fetched:
        last = max(last, _month_before(fetched))
        if last == f"{fetched:%Y-%m}":
            last = _month_before(fetched)
    last = min(last, _month_before(today))
    return (months[0], last) if months[0] <= last else None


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
    spans: dict[str, Span],
    window: Span | None = None,
) -> tuple[list[str], dict[str, list[int | None]]]:
    """Put riders on one run of months, cut to ``window``.

    Returns the months, and each rider's count per month: zero for a month
    without rides inside their span, None outside it. A rider with no span,
    or nothing in the window, is left out.
    """
    if window:
        spans = {
            name: (max(first, window[0]), min(last, window[1]))
            for name, (first, last) in spans.items()
        }
    spans = {name: span for name, span in spans.items() if span[0] <= span[1]}
    if not spans:
        return [], {}

    periods = months_between(
        min(first for first, _ in spans.values()),
        max(last for _, last in spans.values()),
    )
    series: dict[str, list[int | None]] = {}
    for name, (first, last) in spans.items():
        by_month = dict(rider_counts[name])
        series[name] = [
            by_month.get(p, 0) if first <= p <= last else None for p in periods
        ]
    return periods, series


def months_between(first: str, last: str) -> list[str]:
    """Every month from ``first`` to ``last``, both included."""
    year, month = map(int, first.split("-"))
    months = [first]
    while months[-1] < last:
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
        months.append(f"{year:04d}-{month:02d}")
    return months


def _month_before(day: date) -> str:
    return f"{day.replace(day=1) - timedelta(days=1):%Y-%m}"
