"""What's new for a rider: firsts (a system, line or station they had never
ridden), records (busiest month, longest streak, a round number of rides) and
changing places with a friend in this month's race.

The dashboard shows the biggest unseen news in a strip on top, and tags the
rides that were firsts in the rides feed.

Someone new to ClipperTV, or to transit, would have news every day, so:

- nothing before ``since`` (the day their first import finished) is news, and
- a first only counts after ``SETTLED`` days of rides to compare it with.
"""

from __future__ import annotations

from collections.abc import Collection as Keys
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from clippertv.analytics.routes import (
    Collection,
    reach_system,
    route_key,
    station_name,
)
from clippertv.analytics.standings import Pass
from clippertv.analytics.streaks import current_streak, runs, unit_start
from clippertv.derive.modes import FERRY, LYFT_BIKE, STATION_SYSTEMS, line_name
from clippertv.stations.lines import lines_by_code

SETTLED = 60  # days of riding before a first means anything
CURRENT = 30  # days news stays up, unless it's dismissed
MIN_MONTHS = 6  # months a busiest month has to beat
# The least that counts as a record.
MIN_MONTH, MIN_WEEK, MIN_DAY = 10, 10, 5
MIN_STREAK = {"days": 7, "weeks": 6}

PLACES = {"1st": "first", "2nd": "second", "3rd": "third", "4th": "fourth"}
PLACES |= {"5th": "fifth", "6th": "sixth", "7th": "seventh", "8th": "eighth"}

DayCounts = Sequence[tuple[date, int]]  # rides per day, oldest first


@dataclass(frozen=True)
class News:
    key: str  # remembered once dismissed
    label: str  # "New line"
    title: str  # "Muni 28"
    detail: str  # "19th Avenue"
    day: date
    system: str | None = None  # whose color it wears
    share: str | None = None  # its share image (share/build.py)
    color: str | None = None  # a friend's, for a race: it opens the standings
    # The rides feed filter that shows it; empty when no filter does.
    rides: dict[str, str] = field(default_factory=dict)

    @property
    def brief(self) -> str:
        """Its title in the middle of a sentence."""
        # A friend's name keeps its capital.
        named = self.color and not self.title.startswith("You ")
        if self.system or named or self.title[0].isdigit():
            return self.title
        return (self.title[0].lower() + self.title[1:]).removesuffix(" yet")


@dataclass(frozen=True)
class First:
    """The first ride on a system, on a line, or at a station."""

    kind: str  # "system", "line", "station" or "terminal"
    id: str
    operator: str
    ts: datetime

    @property
    def label(self) -> str:
        return f"New {self.kind}"


def firsts(rows: Iterable[tuple]) -> list[First]:
    """Every first in ``QueryLayer.route_counts`` rows, biggest kinds first.

    One per ride: a first ride on SamTrans isn't also a new SamTrans line.
    """
    found: dict[tuple[str, str], First] = {}
    start: datetime | None = None

    def note(kind: str, ident: str, op: str, ts: datetime) -> None:
        known = found.get((kind, ident))
        if known is None or ts < known.ts:
            found[kind, ident] = First(kind, ident, op, ts)

    for op, _mode, route, station, end, _month, _rides, first in rows:
        if op == LYFT_BIKE:
            continue
        ts = datetime.fromisoformat(first)
        start = min(start or ts, ts)
        note("system", reach_system(op), op, ts)
        key = route_key(op, route, station, end)
        if key and key[1] and (op, key[1]) in lines_by_code():
            note("line", f"{op}:{key[1]}", op, ts)
        if op in STATION_SYSTEMS:
            kind = "terminal" if reach_system(op) == FERRY else "station"
            for sid in filter(None, (station, end)):
                note(kind, sid, op, ts)
    if start is None:
        return []
    order = {"system": 0, "line": 1, "station": 2, "terminal": 2}
    taken: set[tuple[str, datetime]] = set()
    out = []
    for f in sorted(found.values(), key=lambda f: (order[f.kind], f.ts, f.id)):
        if (f.operator, f.ts) in taken or f.ts < start + timedelta(days=SETTLED):
            continue
        taken.add((f.operator, f.ts))
        out.append(f)
    return out


def ride_tags(rows: Iterable[tuple]) -> dict[tuple[str, datetime], str]:
    """What to tag each ride that was a first with, by (operator, time)."""
    return {(f.operator, f.ts): f.label for f in firsts(rows)}


def latest_news(
    rows: Iterable[tuple],
    *,
    days: DayCounts,
    months: Mapping[str, int],
    reach: Iterable[Collection],
    systems: tuple[int, int],
    since: date | None,
    through: date,
    seen: Keys[str] = (),
    passes: Iterable[Pass] = (),
    current: int = CURRENT,
) -> list[News]:
    """The rider's unseen news as of ``through``, biggest first.

    ``rows`` are ``QueryLayer.route_counts``; ``days`` and ``months`` (YYYY-MM)
    their rides per day and month; ``reach`` and ``systems`` how much of each
    system, and how many of all systems, they've ridden. ``since`` is None for
    a rider whose history isn't in yet: they have no news. ``passes`` are
    ``standings.passes``. ``current`` is how many days back news goes.
    """
    if since is None:
        return []
    new = firsts(rows)
    places = [f for f in new if f.kind != "system"]
    places.sort(key=lambda f: f.ts, reverse=True)
    found = [
        *(_first(f, reach, systems) for f in new if f.kind == "system"),
        _busiest_month(months, days, through),
        _round_number(months, days),
        *(_passed(p) for p in passes if not _told(p, seen)),
        _busiest_since(months, through),
        _longest_streak(days, through),
        _busiest_week(days),
        _busiest_day(days),
        *(_first(f, reach, systems) for f in places),
    ]
    oldest = max(since, through - timedelta(days=current))
    news = [n for n in found if n and n.day > oldest]
    # A record month brings record weeks and days with it: one is enough.
    busiest = [n for n in news if n.title.startswith("Busiest ")]
    return [n for n in news if n.key not in seen and n not in busiest[1:]]


def _first(first: First, reach: Iterable[Collection], systems: tuple[int, int]) -> News:
    key = f"{first.kind}:{first.id}"
    day, op = first.ts.date(), first.operator
    if first.kind == "system":
        detail = f"{systems[0]} of {systems[1]} systems"
        rides = {"operator": op}
        return News(key, first.label, op, detail, day, op, "systems", rides=rides)
    if first.kind == "line":
        code = first.id.partition(":")[2]
        name = line_name(op, code) or ""
        rides = {"line": first.id}
        return News(key, first.label, f"{op} {code}", name, day, op, rides=rides)
    seen = next((c for c in reach if c.system == reach_system(op)), None)
    detail = f"{seen.seen} of {seen.total} {seen.label}" if seen else op
    rides = {"station": first.id}
    return News(key, first.label, station_name(first.id), detail, day, op, rides=rides)


def _passed(p: Pass) -> News:
    name, rides = p.friend.name, "ride" if p.lead == 1 else "rides"
    if p.ahead:
        title = f"You passed {name}"
        month = f"{date.fromisoformat(f'{p.month}-01'):%B}"
        place = PLACES.get(p.place, p.place)
        detail = f"You’re in {place} place for {month}"
    else:
        title, detail = f"{name} passed you", f"{p.lead} {rides} to catch up"
    key = f"{_pass_prefix(p)}{p.day}"
    return News(key, "Race", title, detail, p.day, color=p.friend.color)


def _pass_prefix(p: Pass) -> str:
    return f"pass:{p.month}:{p.friend.id}:{'up' if p.ahead else 'down'}:"


def _told(p: Pass, seen: Keys[str]) -> bool:
    """Whether the rider has dismissed this pass.

    Rides that arrive late can move its day, so any day since they last
    changed places counts as the same one.
    """
    prefix = _pass_prefix(p)
    days = [k.removeprefix(prefix) for k in seen if k.startswith(prefix)]
    return any(not p.before or day > p.before.isoformat() for day in days)


def _busiest_month(
    months: Mapping[str, int], days: DayCounts, through: date
) -> News | None:
    """This month or the last one, if it has more rides than any before it."""
    this = f"{through:%Y-%m}"
    for month in (this, _before(this)):
        rides = months.get(month, 0)
        past = {m: n for m, n in months.items() if m < month and n}
        if len(past) < MIN_MONTHS or rides < MIN_MONTH:
            continue
        best = max(sorted(past), key=lambda m: past[m])
        mine = [(d, n) for d, n in days if f"{d:%Y-%m}" == month]
        day = _reached(past[best] + 1, rides, mine)
        if day is None:
            continue
        return News(
            f"month:{month}",
            "Record",
            "Busiest month yet",
            f"{rides} rides in {_month(month)},"
            f" up from {past[best]} in {_month(best, month)}",
            day,
            share=f"rides:{month}",
            rides={"period": month},
        )
    return None


def _busiest_since(months: Mapping[str, int], through: date) -> News | None:
    """Last month, if it beat at least the six before it but not every one."""
    month = _before(f"{through:%Y-%m}")
    rides = months.get(month, 0)
    if rides < MIN_MONTH:
        return None
    back, beaten = _before(month), 0
    first = min(m for m, n in months.items() if n)
    while back >= first and months.get(back, 0) < rides:
        back, beaten = _before(back), beaten + 1
    if back < first or beaten < MIN_MONTHS:
        return None
    return News(
        f"since:{month}",
        "Record",
        f"Busiest month since {_month(back, month)}",
        f"{rides} rides in {_month(month)}",
        date.fromisoformat(f"{through:%Y-%m}-01") - timedelta(days=1),
        share=f"rides:{month}",
        rides={"period": month},
    )


def _round_number(months: Mapping[str, int], days: DayCounts) -> News | None:
    """The last round number of rides passed: 100, 250, 500, then every 500."""
    total = sum(months.values())
    mark = max((n for n in (100, 250) if n <= total), default=0)
    mark = total // 500 * 500 or mark
    day = _reached(mark, total, days) if mark else None
    if day is None:
        return None
    first = min(m for m, n in months.items() if n)
    since = f"Since {date.fromisoformat(f'{first}-01'):%B %Y}"
    return News(
        f"rides:{mark}", "Milestone", f"{mark:,} rides", since, day, share="rides:all"
    )


def _longest_streak(days: DayCounts, through: date) -> News | None:
    """The streak going now, once it's longer than any before it."""
    ridden = [d for d, _ in days]
    for unit, least in MIN_STREAK.items():
        now = current_streak(ridden, unit, through)
        if not now or now.length < least:
            continue
        old = max((r.length for r in runs(ridden, unit)[:-1]), default=0)
        if not 1 < old < now.length:
            continue
        step = 7 if unit == "weeks" else 1
        return News(
            f"streak:{unit}:{now.first}",
            "Record",
            "Longest streak yet",
            f"{now.length} {unit}, up from {old}",
            max(now.first, unit_start(now.first, unit) + timedelta(days=old * step)),
            share=now.key,
        )
    return None


def _busiest_week(days: DayCounts) -> News | None:
    weeks: dict[date, int] = {}
    for day, n in days:
        week = unit_start(day, "weeks")
        weeks[week] = weeks.get(week, 0) + n
    if not (record := _latest_record(list(weeks.items()), MIN_WEEK)):
        return None
    week, rides, old = record
    mine = [(d, n) for d, n in days if unit_start(d, "weeks") == week]
    day = _reached(old + 1, rides, mine) or week
    detail = f"{rides} rides, up from {old}"
    key = f"week:{week}"  # also the rides feed's name for it
    return News(key, "Record", "Busiest week yet", detail, day, rides={"period": key})


def _busiest_day(days: DayCounts) -> News | None:
    if not (record := _latest_record(days, MIN_DAY)):
        return None
    day, rides, old = record
    detail = f"{rides} rides on {day:%b} {day.day}, up from {old}"
    rides_that_day = {"period": day.isoformat()}
    return News(
        f"day:{day}", "Record", "Busiest day yet", detail, day, rides=rides_that_day
    )


def _latest_record(counts: DayCounts, least: int) -> tuple[date, int, int] | None:
    """The last (day, rides, old record) that beat everything before it."""
    record, best = None, 0
    for day, n in counts:
        settled = day >= counts[0][0] + timedelta(days=SETTLED)
        if n > best and n >= least and settled:
            record = day, n, best
        best = max(best, n)
    return record


def _reached(target: int, total: int, days: DayCounts) -> date | None:
    """The day a count now at ``total`` got to ``target``.

    Counted back from the end: rides without a real date (added by hand) are
    in the total but not in ``days``.
    """
    if total < target:
        return None
    for day, n in reversed(days):
        total -= n
        if total < target:
            return day
    return None


def _before(month: str) -> str:
    """'2026-01' -> '2025-12'."""
    return f"{date.fromisoformat(f'{month}-01') - timedelta(days=1):%Y-%m}"


def _month(month: str, beside: str | None = None) -> str:
    """'July', or 'July 2024' when that isn't the year of ``beside``."""
    day = date.fromisoformat(f"{month}-01")
    return f"{day:%B}" if month[:4] == (beside or month)[:4] else f"{day:%B %Y}"
