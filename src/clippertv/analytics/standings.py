"""Who's ahead: riders ranked by rides in a month or a year.

Like the Friends chart (``comparison``), nobody is ranked on data we don't
have. A finished month ranks the people whose data covers all of it. The
month and year under way rank the people whose rides are current; the others
sit out until theirs are.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date

from clippertv.analytics.comparison import Span

# Someone whose rides were brought in this recently still counts as current,
# so a missed morning import doesn't drop them from the race.
CURRENT_DAYS = 3
# Until the data passes this day of a month, the last one's result shows.
SETTLING_DAYS = 3


@dataclass(frozen=True)
class Racer:
    """One person in the race: rides by month ('YYYY-MM') and what they cover."""

    name: str
    color: str
    rides: Mapping[str, int]
    span: Span | None  # the complete months their data covers
    fetched: date | None  # when their rides were last brought in
    me: bool = False

    def is_current(self, today: date) -> bool:
        """Whether their rides are recent enough for the month under way."""
        return bool(self.fetched and (today - self.fetched).days <= CURRENT_DAYS)

    def total(self, period: str) -> int:
        """Rides in a 'YYYY' or 'YYYY-MM'."""
        return sum(n for month, n in self.rides.items() if month.startswith(period))


@dataclass(frozen=True)
class Row:
    """A racer's line in the standings."""

    name: str
    color: str
    rides: int
    place: str  # "1st"; tied people share one
    share: float  # of the leader's rides, 0 to 1
    me: bool


@dataclass(frozen=True)
class Standing:
    """The viewer's place in one month or year, and everyone's."""

    period: str
    live: bool  # still under way
    rows: list[Row]
    place: str
    gap: str  # "4 behind Maya", "6 ahead of Maya" or "tied with Maya"
    sitting_out: list[str]  # people whose rides aren't current, when live

    @property
    def first(self) -> bool:
        """Whether the viewer is in first place, tied or not."""
        return self.place == "1st"


def live_month(racers: Sequence[Racer], today: date) -> str | None:
    """The month under way in the viewer's data, if that is current."""
    me = _viewer(racers)
    if me is None or me.fetched is None or not me.is_current(today):
        return None
    return f"{me.fetched:%Y-%m}"


def headline_period(racers: Sequence[Racer], period: str, today: date) -> str:
    """The month to give a place for beside ``period``'s ride count.

    The same one, except in a month's first days, when one ride can decide
    the order: then it's the month that just ended.
    """
    me = _viewer(racers)
    settling = me and me.fetched and me.fetched.day <= SETTLING_DAYS
    if settling and period == live_month(racers, today):
        return _month_before(period)
    return period


def standing(racers: Sequence[Racer], period: str, today: date) -> Standing | None:
    """The race in a 'YYYY' or 'YYYY-MM', or None with nobody to race in it."""
    me = _viewer(racers)
    if me is None:
        return None
    month = live_month(racers, today)
    live = bool(month and month.startswith(period))
    if live:
        entered = [r for r in racers if r.is_current(today)]
    else:
        last = period if len(period) == 7 else f"{period}-12"
        entered = [r for r in racers if r.span and r.span[0] <= last <= r.span[1]]
    totals = {r.name: r.total(period) for r in entered}
    if me not in entered or len(entered) < 2 or not any(totals.values()):
        return None

    # Tied people keep the viewer first, then the order they became friends.
    entered.sort(key=lambda r: (-totals[r.name], not r.me))
    most = totals[entered[0].name]
    rows = [
        Row(
            name=r.name,
            color=r.color,
            rides=totals[r.name],
            place=_ordinal(1 + sum(n > totals[r.name] for n in totals.values())),
            share=totals[r.name] / most,
            me=r.me,
        )
        for r in entered
    ]
    return Standing(
        period=period,
        live=live,
        rows=rows,
        place=next(row.place for row in rows if row.me),
        gap=_gap(rows),
        sitting_out=[r.name for r in racers if r not in entered] if live else [],
    )


def _viewer(racers: Sequence[Racer]) -> Racer | None:
    return next((r for r in racers if r.me), None)


def _gap(rows: list[Row]) -> str:
    """How far the viewer is from the person to catch, or to stay ahead of."""
    me = next(row for row in rows if row.me)
    others = [row for row in rows if not row.me]
    if tied := [row for row in others if row.rides == me.rides]:
        return f"tied with {tied[0].name}"
    if ahead := [row for row in others if row.rides > me.rides]:
        return f"{ahead[-1].rides - me.rides:,} behind {ahead[-1].name}"
    return f"{me.rides - others[0].rides:,} ahead of {others[0].name}"


def _ordinal(n: int) -> str:
    if n % 100 in (11, 12, 13):
        return f"{n}th"
    suffix = {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def _month_before(period: str) -> str:
    year, month = map(int, period.split("-"))
    return f"{year - 1}-12" if month == 1 else f"{year}-{month - 1:02d}"
