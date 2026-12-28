"""Who's ahead: riders ranked by rides in a month or a year.

Like the Friends chart (``comparison``), nobody is ranked on data we don't
have. A finished month ranks the people whose data covers all of it. The
month and year under way rank the people whose rides are current; the others
sit out until theirs are.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta

from clippertv.analytics.comparison import Span

# Someone whose rides were brought in this recently still counts as current,
# so a missed morning import doesn't drop them from the race.
CURRENT_DAYS = 3
# Until the data passes this day of a month, the last one's result shows.
SETTLING_DAYS = 3
# Passes: none in a month's first days, when places flip constantly, and later
# only by a clear lead, so two people neck and neck don't trade them daily.
QUIET_DAYS = 7
CLEAR_LEAD = 2


@dataclass(frozen=True)
class Racer:
    """One person in the race: rides by month ('YYYY-MM') and what they cover."""

    name: str
    color: str
    rides: Mapping[str, int]
    span: Span | None  # the complete months their data covers
    fetched: date | None  # when their rides were last brought in
    me: bool = False
    id: str = ""  # tells two people's passes apart
    days: Mapping[date, int] = field(default_factory=dict)  # rides, lately
    since: date | None = None  # when they and the viewer started racing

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

    @property
    def won(self) -> bool:
        """Whether the period is over and the viewer finished first, alone."""
        firsts = sum(row.place == "1st" for row in self.rows)
        return self.first and firsts == 1 and not self.live


@dataclass(frozen=True)
class Leader:
    """How many months someone was in first place."""

    name: str
    months: int
    me: bool


@dataclass(frozen=True)
class AllTime:
    """Months in first place, over all the finished ones."""

    leaders: list[Leader]  # most months first: the viewer, and whoever ever led
    months: int  # the viewer's in first place, ties included
    best: Standing  # the viewer's best finish, the latest of them


@dataclass(frozen=True)
class Pass:
    """The viewer and a friend changing places in the month under way."""

    month: str  # 'YYYY-MM'
    friend: Racer
    ahead: bool  # the viewer is the one ahead now
    lead: int  # rides between them now
    place: str  # the viewer's, now
    day: date
    before: date | None  # the last time they changed places before that


def passes(racers: Sequence[Racer], today: date) -> list[Pass]:
    """Who the viewer last passed, or was passed by, this month, newest first.

    One for each friend at most, and only while it still holds. It's worked
    out from the days rides were taken, not when they arrived.
    """
    me = _viewer(racers)
    month = live_month(racers, today)
    race = standing(racers, month, today) if month else None
    if me is None or month is None or race is None:
        return []
    found = []
    for friend in racers:
        if friend.me or not friend.is_current(today):
            continue
        flips = _flips(me, friend, month)
        lead = me.total(month) - friend.total(month)
        if not flips or not lead or (friend.since and flips[-1][0] <= friend.since):
            continue
        day, ahead = flips[-1]
        if ahead == (lead > 0):
            before = flips[-2][0] if len(flips) > 1 else None
            found.append(Pass(month, friend, ahead, abs(lead), race.place, day, before))
    return sorted(found, key=lambda p: p.day, reverse=True)


def _flips(me: Racer, friend: Racer, month: str) -> list[tuple[date, bool]]:
    """Each day the lead changed hands, and whether the viewer took it."""
    fetched = [r.fetched for r in (me, friend) if r.fetched]
    day, gap = date.fromisoformat(f"{month}-01"), 0
    leading: bool | None = None
    flips = []
    # Up to the last full day both people's rides cover.
    while day < min(fetched) and f"{day:%Y-%m}" == month:
        gap += me.days.get(day, 0) - friend.days.get(day, 0)
        quiet = day.day <= QUIET_DAYS
        if abs(gap) >= (1 if quiet else CLEAR_LEAD) and leading != (gap > 0):
            if leading is not None and not quiet:
                flips.append((day, gap > 0))
            leading = gap > 0
        day += timedelta(days=1)
    return flips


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


def all_time(months: Iterable[Standing]) -> AllTime | None:
    """How often each person led, over the finished ones of ``months``.

    Every month ranks only the people whose data covers it, so nobody is
    behind for months we don't have. People tied for first both led.
    """
    done = sorted((m for m in months if not m.live), key=lambda m: m.period)
    if not done:
        return None
    led = Counter(r.name for m in done for r in m.rows if r.place == "1st")
    me = next(row.name for row in done[-1].rows if row.me)
    leaders = [Leader(name, led[name], name == me) for name in {me, *led}]
    leaders.sort(key=lambda r: (-r.months, not r.me, r.name))
    # The latest of their best: min keeps the first it meets.
    best = min(reversed(done), key=lambda m: int(m.place[:-2]))
    return AllTime(
        leaders=leaders,
        months=led[me],
        best=best,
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
