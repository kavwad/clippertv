"""Which images a rider can share, and each one filled in from their rides."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from clippertv.analytics.routes import (
    PAIR_SYSTEMS,
    clipper_systems,
    reach_system,
    summarize,
)
from clippertv.config import config
from clippertv.derive.modes import LYFT_BIKE
from clippertv.share import cards

MIN_DAYS = 3  # shorter runs aren't a streak worth posting
MIN_WEEKS = 3
MAX_LINES = 12
ALL = "all"  # a rider's whole history, in place of a year or month


@dataclass(frozen=True)
class Choice:
    """One image on offer. ``key`` names it in the URL."""

    key: str  # "rides:2026", "rides:all", "line:2026:AC Transit:51B", "streak:days"
    label: str


@dataclass(frozen=True)
class Group:
    """A kind of image, with the choices within it (years, lines...)."""

    kind: str
    label: str
    choices: list[Choice]


@dataclass(frozen=True)
class Streak:
    first: date
    length: int  # days or weeks


def longest_run(days: Iterable[date], step: int = 1) -> Streak | None:
    """The longest run of dates ``step`` days apart, the latest if tied."""
    best: Streak | None = None
    start = previous = None
    for day in sorted(set(days)):
        if previous is None or start is None or (day - previous).days != step:
            start = day
        previous = day
        length = (day - start).days // step + 1
        if best is None or length >= best.length:
            best = Streak(start, length)
    return best


def longest_week_run(days: Iterable[date]) -> Streak | None:
    """The longest run of Sunday-to-Saturday weeks with a ride in each."""
    return longest_run((d - timedelta(days=(d.weekday() + 1) % 7) for d in days), 7)


class ShareData:
    """A rider's rides, as the share images need them.

    ``rows`` are ``QueryLayer.route_counts`` rows; ``days`` the dates with a
    ride whose date is known; ``name`` the display name they chose, if any;
    ``today`` the last day their data covers. ``rides_between`` counts rides in
    [start, end), for comparing a year or month still under way.
    ``whole`` is False when a source stops before ``today`` (a bank card not
    uploaded lately), so an unfinished period can't be compared fairly.

    Ride totals leave out Lyft Bike, which has a line image of its own, unless
    it's all they ride; ``days`` and ``rides_between`` should do the same.
    """

    def __init__(
        self,
        rows: Sequence[tuple],
        days: Sequence[date],
        *,
        name: str | None,
        today: date,
        rides_between: Callable[[date, date], int],
        whole: bool = True,
    ) -> None:
        self.rows = rows
        self.days = days
        self.name = name
        self.today = today
        self.rides_between = rides_between
        self.whole = whole
        self._counted = [r for r in rows if r[0] != LYFT_BIKE] or rows
        self._totals: dict[str, int] = defaultdict(int)
        for _op, _mode, _route, _a, _b, month, rides, _first in self._counted:
            self._totals[month] += rides
            self._totals[month[:4]] += rides
            self._totals[ALL] += rides

    # --- What's on offer ---

    def groups(self) -> list[Group]:
        periods = sorted(self._totals, reverse=True)
        years = [p for p in periods if len(p) == 4]
        months = [p for p in periods if len(p) == 7][:12]
        out = []
        if years:
            out += [
                Group(
                    "year",
                    "Year",
                    [
                        *(Choice(f"rides:{y}", y) for y in years),
                        Choice(f"rides:{ALL}", "All time"),
                    ],
                ),
                Group(
                    "month",
                    "Month",
                    [Choice(f"rides:{m}", _month_name(m)) for m in months],
                ),
            ]
        if any(s.ridden for s in self._systems()):
            out.append(Group("systems", "Systems", [Choice("systems", "All time")]))
        lines = [c for y in years[:2] for c in self._line_choices(y)]
        if lines:
            out.append(Group("line", "Line", lines))
        streaks = []
        run = longest_run(self.days)
        if run and run.length >= MIN_DAYS:
            streaks.append(Choice("streak:days", f"{run.length} days in a row"))
        run = longest_week_run(self.days)
        if run and run.length >= MIN_WEEKS:
            streaks.append(Choice("streak:weeks", f"{run.length} weeks in a row"))
        if streaks:
            out.append(Group("streak", "Streak", streaks))
        return out

    def svg(self, key: str) -> str | None:
        """The image for a choice's key, or None if there's no such ride."""
        kind, _, rest = key.partition(":")
        if kind == "rides":
            return self._rides(rest)
        if kind == "systems" and not rest:
            return self._systems_card()
        if kind == "line":
            year, _, line = rest.partition(":")
            system, _, code = line.partition(":")
            return self._line(year, system, code or None)
        if kind == "streak":
            return self._streak(rest)
        return None

    # --- The images ---

    def _rides(self, period: str) -> str | None:
        total = self._totals.get(period, 0)
        if not total:
            return None
        by_system: dict[str, int] = defaultdict(int)
        for op, _mode, _route, _a, _b, month, rides, _first in self._counted:
            if period == ALL or month.startswith(period):
                by_system[op] += rides
        if period == ALL:
            title = "all-time rides"
            first = min(m for m in self._totals if len(m) == 7)
            note = [f"since {_month_name(first)}"]
        else:
            title = period if len(period) == 4 else _month_name(period)
            note = self._note(period, total)
        return cards.rides_card(
            cards.owner(self.name, title),
            total,
            note,
            [cards.Slice(op, n, system_color(op)) for op, n in by_system.items()],
        )

    def _note(self, period: str, total: int) -> list[str]:
        """How many more rides than the period before, if it's more.

        A period under way is compared with the same days of the one before.
        Says nothing when it's fewer (nobody shares that), or when the rider's
        history doesn't reach back over all of the earlier period.
        """
        start, end = _span(period)
        before_start, before_end = _span(_before(period))
        under_way = self.today < end - timedelta(days=1)
        months = [m for m in self._totals if len(m) == 7]
        # The first month on record may itself be partial, which matters for
        # a month but hardly for a year.
        earliest, needed = min(months), f"{before_start:%Y-%m}"
        reaches = earliest < needed or (len(period) == 4 and earliest == needed)
        if under_way and not self.whole:
            return ["so far"]
        if not reaches:
            return ["so far"] if under_way else []
        if under_way:
            through = self.today + timedelta(days=1)
            before_end = min(_same_point(before_start, start, through), before_end)
        diff = total - self.rides_between(before_start, before_end)
        named = f"{before_start:%Y}" if len(period) == 4 else f"{before_start:%B}"
        if diff <= 0:
            return ["so far"] if under_way else []
        if under_way:
            return [f"{diff:,} more than", f"this time in {named}"]
        return [f"{diff:,} more", f"than in {named}"]

    def _systems(self) -> list[cards.System]:
        ridden = {reach_system(row[0]) for row in self.rows}
        return [
            cards.System(name, system_color(name), name in ridden)
            for name in sorted(clipper_systems(), key=str.lower)
        ]

    def _systems_card(self) -> str | None:
        systems = self._systems()
        if not any(s.ridden for s in systems):
            return None
        return cards.systems_card(cards.owner(self.name, "Bay Area"), systems)

    def _in_year(self, year: str) -> list[tuple]:
        return [r for r in self.rows if r[5][:4] == year]

    def _line_choices(self, year: str) -> list[Choice]:
        """The year's most ridden bus and rail lines, and whole systems where
        Clipper records stations instead of a line."""
        rows = self._in_year(year)
        found: list[tuple[int, Choice]] = []
        by_system: dict[str, int] = defaultdict(int)
        for row in rows:
            by_system[row[0]] += row[6]
        for op, rides in by_system.items():
            if op in PAIR_SYSTEMS:
                key = f"line:{year}:{op}"
                found.append((rides, Choice(key, f"{op}, {year}")))
        summary = summarize(rows)
        for s in summary.routes if summary else []:
            if s.code:
                key = f"line:{year}:{s.system}:{s.code}"
                found.append((s.total, Choice(key, f"{s.system} {s.code}, {year}")))
        found.sort(key=lambda f: (-f[0], f[1].label))
        return [choice for _, choice in found[:MAX_LINES]]

    def _line(self, year: str, system: str, code: str | None) -> str | None:
        rows = [r for r in self._in_year(year) if r[0] == system]
        summary = summarize(rows)
        note = f"in {year}"
        if code:
            routes = summary.routes if summary else []
            line = next((s for s in routes if s.code == code), None)
            if line is None:
                return None
            color = config.transit_categories.get_color(line.category)
            return cards.line_card(
                system, code, line.name, line.total, _rides(line.total, note), color
            )
        rides = sum(r[6] for r in rows)
        if not rides or system not in PAIR_SYSTEMS:
            return None
        reach = next(iter(summary.collections), None) if summary else None
        # A ferry operator's terminals are counted with the other ferries', so
        # "of N" would be wrong for it.
        seen = f"{reach.seen} {_unit(reach.unit, reach.seen)}" if reach else ""
        if reach and reach.total and reach.system == system:
            seen = f"{reach.seen} of {reach.total} {reach.unit}"
        return cards.line_card(
            cards.owner(self.name, year),
            system,
            seen,
            rides,
            _rides(rides, note),
            system_color(system),
        )

    def _streak(self, unit: str) -> str | None:
        title = cards.owner(self.name, "streak")
        if unit == "days":
            run = longest_run(self.days)
            if run and run.length >= MIN_DAYS:
                last = run.first + timedelta(days=run.length - 1)
                return cards.day_streak_card(title, run.first, last)
        if unit == "weeks":
            run = longest_week_run(self.days)
            if run and run.length >= MIN_WEEKS:
                end = run.first + timedelta(days=7 * run.length)
                ridden = [d for d in self.days if run.first <= d < end]
                return cards.week_streak_card(
                    title, min(ridden), max(ridden), run.length
                )
        return None


def system_color(name: str) -> str:
    """A system's color: Muni's is its buses', and the ferries share one."""
    alias = {"Muni": "Muni Bus", "Ferry": "SF Bay Ferry"}
    return config.transit_categories.get_color(alias.get(name, name))


def _rides(count: int, when: str) -> str:
    return f"{'ride' if count == 1 else 'rides'} {when}"


def _unit(unit: str, count: int) -> str:
    return unit.removesuffix("s") if count == 1 else unit


def _month_name(period: str) -> str:
    return f"{datetime.strptime(period, '%Y-%m'):%B %Y}"


def _span(period: str) -> tuple[date, date]:
    """A 'YYYY' or 'YYYY-MM' period's first day and the day after its last."""
    if len(period) == 4:
        year = int(period)
        return date(year, 1, 1), date(year + 1, 1, 1)
    start = date.fromisoformat(f"{period}-01")
    return start, (start + timedelta(days=32)).replace(day=1)


def _before(period: str) -> str:
    if len(period) == 4:
        return str(int(period) - 1)
    return f"{date.fromisoformat(f'{period}-01') - timedelta(days=1):%Y-%m}"


def _same_point(before: date, start: date, until: date) -> date:
    """As far into the period starting ``before`` as ``until`` is into ``start``'s.

    By calendar day, so a leap day doesn't shift the comparison.
    """
    if before.year == start.year or before.month != start.month:
        return before + (until - start)  # months
    try:
        return until.replace(year=until.year - 1)
    except ValueError:  # February 29
        return date(until.year - 1, 3, 1)
