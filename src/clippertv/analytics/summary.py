"""Summary stats computation for the dashboard."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

from clippertv.data.domain import AggregateBucket, RiderSummary
from clippertv.derive.modes import LYFT_BIKE


@dataclass(frozen=True)
class MonthToDate:
    """This month so far and the same days of last month (ends exclusive)."""

    start: date
    end: date
    prev_start: date
    prev_end: date

    @property
    def through(self) -> date:
        """The last day counted."""
        return self.end - timedelta(days=1)


def covered_through(as_of: date, newest_ride: date | None) -> date:
    """The last day a fetch made on ``as_of`` covers.

    The daily fetch runs before dawn, so that is the day before, unless a
    later fetch already brought in rides from the day itself.
    """
    day_before = as_of - timedelta(days=1)
    return max(day_before, newest_ride) if newest_ride else day_before


def month_to_date(period: str, as_of: date, through: date) -> MonthToDate | None:
    """The spans to compare if ``period`` ('YYYY-MM') was still under way.

    ``as_of`` is the day the data was last fetched. A month is under way
    when that day falls inside it; once the data reaches the next month, the
    month is complete and gets compared whole. ``through`` is the last day to
    count. Last month is cut at the same day of the month, or at its own end
    if it is shorter.
    """
    start = date.fromisoformat(f"{period}-01")
    if (as_of.year, as_of.month) != (start.year, start.month):
        return None
    prev_start = (start - timedelta(days=1)).replace(day=1)
    through = max(through, start)
    prev_end = min(prev_start + timedelta(days=through.day), start)
    return MonthToDate(start, through + timedelta(days=1), prev_start, prev_end)


def last_month_end(month_start: date, prev_start: date, covered: date) -> date:
    """Where to cut last month for a source covering this month up to ``covered``.

    The same number of days in, exclusive: nothing if the source stops before
    this month starts, all of last month if it covers this one whole.
    """
    prev_next = (prev_start + timedelta(days=32)).replace(day=1)
    if covered < month_start:
        return prev_start
    if covered >= (month_start + timedelta(days=32)).replace(day=1) - timedelta(days=1):
        return prev_next
    return min(prev_start + timedelta(days=covered.day), prev_next)


def compute_summary(
    current_month: list[AggregateBucket],
    previous_month: list[AggregateBucket],
    *,
    most_recent_date: str | None,
) -> RiderSummary:
    """Compute dashboard summary stats from current and previous month buckets."""
    transit = [b for b in current_month if b.category != LYFT_BIKE]
    pool = transit or current_month
    most_used = max(pool, key=lambda b: b.count).category if pool else "N/A"
    return compare_totals(
        (
            sum(b.count for b in current_month),
            sum(b.total_fare for b in current_month),
        ),
        (
            sum(b.count for b in previous_month),
            sum(b.total_fare for b in previous_month),
        ),
        most_used_mode=most_used,
        most_recent_date=most_recent_date,
    )


def compare_totals(
    now: tuple[int, float],
    before: tuple[int, float],
    *,
    most_used_mode: str,
    most_recent_date: str | None,
) -> RiderSummary:
    """Summary from (boardings, spend) now and in the period compared against.

    Used for whole months and for month to date (the same days last month).
    """
    trips_now, cost_now = now[0], round(now[1])
    trips_prev, cost_prev = before[0], round(before[1])

    trip_diff = trips_prev - trips_now
    cost_diff = cost_prev - cost_now

    return RiderSummary(
        trips_this_month=trips_now,
        cost_this_month=float(cost_now),
        trip_diff=abs(trip_diff),
        trip_diff_text="fewer" if trip_diff >= 0 else "more",
        cost_diff=abs(float(cost_diff)),
        cost_diff_text="less" if cost_diff >= 0 else "more",
        most_used_mode=most_used_mode,
        most_recent_date=most_recent_date or "",
    )
