"""Which images a rider can share, and each one filled in from their rides."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from clippertv.analytics.routes import (
    PAIR_SYSTEMS,
    clipper_systems,
    reach_system,
    summarize,
)
from clippertv.analytics.standings import Standing
from clippertv.analytics.streaks import current_streak
from clippertv.config import config
from clippertv.derive.modes import LYFT_BIKE
from clippertv.share import cards

MIN_MONTHS = 3  # fewer don't make a skyline
MAX_LINES = 5  # a year
ALL = "all"  # a rider's whole history, in place of a year or month


@dataclass(frozen=True)
class Choice:
    """One image on offer. ``key`` names it in the URL."""

    # Its parts are split by colons, the kind first: rides:2026, rides:all, months,
    # line:2026:AC Transit:51B, race:2026-11 or streak:days.
    key: str
    label: str


@dataclass(frozen=True)
class Group:
    """A kind of image, with the choices within it (years, lines...)."""

    kind: str
    label: str
    choices: list[Choice]


class ShareData:
    """A rider's rides, as the share images need them.

    ``rows`` are ``QueryLayer.route_counts`` rows; ``days`` the dates with a
    ride whose date is known; ``name`` the display name they chose, if any;
    ``today`` the last day their data covers. ``rides_between`` counts rides in
    [start, end), for comparing a year or month still under way.
    ``whole`` is False when a source stops before ``today`` (a bank card not
    uploaded lately), so an unfinished period can't be compared fairly.
    ``places`` gives the rider's standing among friends in each of the months
    ('YYYY-MM') asked for that has one.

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
        places: Callable[[Iterable[str]], Mapping[str, Standing]] = lambda _: {},
    ) -> None:
        self.rows = rows
        self.days = days
        self.name = name
        self.today = today
        self.rides_between = rides_between
        self.whole = whole
        self.places = places
        self._counted = [r for r in rows if r[0] != LYFT_BIKE] or rows
        self._totals: dict[str, int] = defaultdict(int)
        for _op, _mode, _route, _a, _b, month, rides, _first in self._counted:
            self._totals[month] += rides
            self._totals[month[:4]] += rides
            self._totals[ALL] += rides

    # --- What's on offer ---

    def groups(self, asked: str | None = None) -> list[Group]:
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
                    [
                        *self._skyline_choices(),
                        *(Choice(f"rides:{m}", _month_name(m)) for m in months),
                    ],
                ),
            ]
        places = self.places(months)
        if won := [m for m in months if m in places and places[m].won]:
            choices = [Choice(f"race:{m}", f"1st in {_month_name(m)}") for m in won]
            out.append(Group("race", "Race", choices))
        if any(s.ridden for s in self._systems()):
            out.append(Group("systems", "Systems", [Choice("systems", "All time")]))
        lines = [c for y in years[:2] for c in self._line_choices(y, asked)]
        lines += [
            Choice(f"line:{y}:{LYFT_BIKE}", f"{LYFT_BIKE}, {y}")
            for y in years[:2]
            if any(row[0] == LYFT_BIKE for row in self._in_year(y))
        ]
        if lines:
            out.append(Group("line", "Line", lines))
        streaks = [
            Choice(run.key, f"{run.length} {unit} in a row")
            for unit in ("days", "weeks")
            if (run := current_streak(self.days, unit, self.today))
        ]
        if streaks:
            out.append(Group("streak", "Streak", streaks))
        return out

    def _skyline_choices(self) -> list[Choice]:
        count = len(self._recent_months())
        if count < MIN_MONTHS:
            return []
        return [Choice("months", f"Last {count} months")]

    def svg(self, key: str) -> str | None:
        """The image for a choice's key, or None if there's no such ride."""
        kind, _, rest = key.partition(":")
        if kind == "rides":
            return self._rides(rest)
        if kind == "months" and not rest:
            return self._skyline()
        if kind == "systems" and not rest:
            return self._systems_card()
        if kind == "line":
            year, _, line = rest.partition(":")
            system, _, code = line.partition(":")
            return self._line(year, system, code or None)
        if kind == "race":
            return self._race(rest)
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

    def _line_choices(self, year: str, asked: str | None = None) -> list[Choice]:
        """The year's most ridden bus and rail lines, and whole systems where
        Clipper records stations instead of a line; ``asked`` too, if it's one."""
        rows = self._in_year(year)
        found: list[tuple[int, Choice]] = []
        by_system: dict[str, int] = defaultdict(int)
        for row in rows:
            by_system[row[0]] += row[6]
        for op, rides in by_system.items():
            if op in PAIR_SYSTEMS and op != LYFT_BIKE:
                key = f"line:{year}:{op}"
                found.append((rides, Choice(key, f"{op}, {year}")))
        summary = summarize(rows)
        for s in summary.routes if summary else []:
            if s.code:
                key = f"line:{year}:{s.system}:{s.code}"
                found.append((s.total, Choice(key, f"{s.system} {s.code}, {year}")))
        found.sort(key=lambda f: (-f[0], f[1].label))
        choices = [choice for _, choice in found]
        return choices[:MAX_LINES] + [c for c in choices[MAX_LINES:] if c.key == asked]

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

    def _race(self, month: str) -> str | None:
        """A month they came first in; nobody else's name or number."""
        if len(month) != 7 or month not in self._totals:
            return None
        place = self.places([month]).get(month)
        if place is None or not place.won:
            return None
        rides = next(row.rides for row in place.rows if row.me)
        others = [row.rides for row in place.rows if not row.me]
        title = cards.owner(self.name, f"race, {_month_name(month)}")
        return cards.first_card(title, rides, others)

    def _streak(self, unit: str) -> str | None:
        if unit not in ("days", "weeks"):
            return None
        run = current_streak(self.days, unit, self.today)
        if run is None:
            return None
        title = cards.owner(self.name, "streak")
        if unit == "days":
            return cards.day_streak_card(title, run.first, run.last)
        return cards.week_streak_card(title, run.first, run.length)

    def _recent_months(self) -> list[tuple[date, int]]:
        """The last 12 months to have a ride, up to the latest, with the
        rides in each. Starts later for a rider whose history does."""
        months = sorted(m for m in self._totals if len(m) == 7)
        if not months:
            return []
        month, first = _span(months[-1])[0], _span(months[0])[0]
        out: list[tuple[date, int]] = []
        while month >= first and len(out) < 12:
            out.append((month, self._totals.get(f"{month:%Y-%m}", 0)))
            month = (month - timedelta(days=1)).replace(day=1)
        return out[::-1]

    def _skyline(self) -> str | None:
        months = self._recent_months()
        if len(months) < MIN_MONTHS:
            return None
        title = cards.owner(self.name, f"last {len(months)} months")
        return cards.skyline_card(title, months)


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
