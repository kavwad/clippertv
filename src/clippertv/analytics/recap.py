"""The season recap: a rider's year, worked out for ``share/recap_cards.py``.

Totals are transit, like the dashboard's: Lyft Bike is only named beside them,
unless it's all the rider rides. Anything the data can't support is left empty,
and its card is skipped (``cards()``).
"""

from __future__ import annotations

import calendar
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from functools import cache

from clippertv.analytics.news import firsts
from clippertv.analytics.routes import (
    PAIR_SYSTEMS,
    clipper_systems,
    reach_system,
    summarize,
)
from clippertv.analytics.standings import Standing
from clippertv.analytics.transfers import TransferSavings
from clippertv.data.domain import AggregateBucket, Purchase, Ride
from clippertv.derive.modes import FERRIES, LYFT_BIKE, line_name
from clippertv.stations.reference import read_distances

MIN_RIDES = 10  # fewer don't make a story
MIN_MONTHS = 3  # with rides, for the skyline
MIN_MILES = 50
MILES_PER_KM = 0.621371
TRAINS = {"BART", "Caltrain", "SMART"}

# What the destination sign can say (scripts/build_sign_words.py draws them).
SIGNS = (
    "OWL",
    "EARLY BIRD",
    "LOCAL",
    "EXPLORER",
    "WEEKENDER",
    "COMMUTER",
    "CONNECTOR",
    "SEA LEGS",
    "ON RAILS",
    "REGULAR",
)


@dataclass(frozen=True)
class Top:
    """The line ridden most, or the system where Clipper records no line."""

    system: str
    category: str  # whose color it wears
    code: str | None
    name: str
    rides: int


@dataclass(frozen=True)
class Bar:
    label: str  # under the bar; empty for most
    rides: int
    lit: int  # how many of them make the rider this type


@dataclass(frozen=True)
class TransitType:
    sign: str  # one of SIGNS
    headline: str
    detail: str
    bars: list[Bar]
    note: tuple[str, ...] = ()


@dataclass(frozen=True)
class Bill:
    """What the year cost. ``lines`` are (what, rides if any, dollars)."""

    lines: list[tuple[str, int | None, float]]
    total: float
    savings: TransferSavings


@dataclass(frozen=True)
class Recap:
    year: int
    name: str | None
    through: date  # the last day the data covers
    rides: int
    bikes: int  # Lyft Bike rides, when they aren't in ``rides``
    by_system: dict[str, int]
    days: dict[date, int]
    months: list[int]  # January up to the latest month covered
    top: Top
    systems: list[str]  # ridden, of those that take Clipper
    new_systems: frozenset[str]
    new_lines: list[tuple[str, str]]  # (operator, code)
    new_stations: int
    lines: int  # different bus and rail lines ridden
    miles: dict[str, float]  # by system, where both ends are known
    kind: TransitType
    bill: Bill | None
    race: Standing | None = None

    @property
    def total_miles(self) -> int:
        return round(sum(self.miles.values()))

    def cards(self) -> list[str]:
        """The cards there's enough to say on, in order."""
        shown = {
            "days": bool(self.days),
            "months": sum(1 for n in self.months if n) >= MIN_MONTHS,
            "systems": bool(self.systems),
            "miles": self.total_miles >= MIN_MILES,
            "bill": self.bill is not None,
            "race": self.race is not None,
        }
        return [card for card in CARDS if shown.get(card, True)]


CARDS = (
    "open",
    "rides",
    "days",
    "months",
    "line",
    "systems",
    "miles",
    "type",
    "bill",
    "race",
    "end",
)
# The rest show ride times, money or friends, and stay with the rider.
SHAREABLE = frozenset({"rides", "days", "months", "line", "systems", "miles", "end"})


def recap_years(rows: Iterable[tuple]) -> dict[int, int]:
    """Transit rides in each year with enough for a recap."""
    rows = list(rows)
    years: Counter[int] = Counter()
    for row in _counted(rows):
        years[int(row[5][:4])] += row[6]
    return {year: n for year, n in sorted(years.items()) if n >= MIN_RIDES}


def finished_years(rows: Iterable[tuple], today: date, early: bool) -> list[int]:
    """The years with a recap to open, newest first.

    A year's opens on January 1; ``early`` (the preview) from December.
    """
    done = today.year if early and today.month == 12 else today.year - 1
    return [year for year in reversed(recap_years(rows)) if year <= done]


def build_recap(
    year: int,
    *,
    name: str | None,
    through: date,
    rows: Sequence[tuple],
    days: Sequence[tuple[date, int]],
    rides: Sequence[Ride],
    buckets: Sequence[AggregateBucket],
    purchases: Sequence[Purchase],
    savings: TransferSavings,
    race: Standing | None = None,
) -> Recap | None:
    """The rider's ``year``, or None without enough rides in it.

    ``rows`` are ``QueryLayer.route_counts`` for all their cards; ``days``,
    ``rides``, ``buckets`` and ``purchases`` cover the cards that count toward
    their totals.
    """
    if year not in recap_years(rows):
        return None
    counted = _counted(rows)
    this_year = [r for r in counted if r[5][:4] == str(year)]
    by_system: Counter[str] = Counter()
    by_month: Counter[int] = Counter()
    for row in this_year:
        by_system[row[0]] += row[6]
        by_month[int(row[5][5:])] += row[6]
    through = min(through, date(year, 12, 31))
    months = max(max(by_month), through.month if through.year == year else 0)
    total = sum(by_system.values())
    all_bikes = sum(r[6] for r in rows if r[0] == LYFT_BIKE and r[5][:4] == str(year))
    known = clipper_systems()
    ridden = {reach_system(op) for op in by_system} & known
    new = [f for f in firsts(counted) if f.ts.year == year]
    summary = summarize(this_year)
    taken = [r for r in rides if r.ts.year == year and r.source != "manual"]
    top = _top(this_year)
    day_counts = {day: n for day, n in days if day.year == year}
    return Recap(
        year=year,
        name=name,
        through=through,
        rides=total,
        bikes=0 if LYFT_BIKE in by_system else all_bikes,
        by_system=dict(by_system),
        days=day_counts,
        months=[by_month[m] for m in range(1, months + 1)],
        top=top,
        systems=sorted(ridden, key=str.lower),
        new_systems=frozenset(f.id for f in new if f.kind == "system") & known,
        new_lines=[
            (f.operator, f.id.partition(":")[2]) for f in new if f.kind == "line"
        ],
        new_stations=sum(f.kind in ("station", "terminal") for f in new),
        lines=sum(1 for r in summary.routes if r.code) if summary else 0,
        miles=_miles(this_year),
        kind=transit_type(taken, day_counts, len(ridden), top),
        bill=_bill(str(year), rides, buckets, purchases, savings),
        race=race,
    )


def _counted(rows: Sequence[tuple]) -> Sequence[tuple]:
    """Transit rides, or Lyft Bike's for a rider with nothing else."""
    return [r for r in rows if r[0] != LYFT_BIKE] or rows


def _top(rows: Sequence[tuple]) -> Top:
    """The most ridden line, or the most ridden system if you tap on and off
    there: which line isn't recorded, and the usual pair of stations can give
    away home and work."""
    by_system: Counter[str] = Counter()
    for row in rows:
        by_system[row[0]] += row[6]
    leader = min(by_system, key=lambda op: (-by_system[op], op))
    summary = summarize(rows)
    lines = [
        Top(r.system, r.category, r.code, r.name, r.total)
        for r in (summary.routes if summary else [])
        if r.code
    ]
    if leader in PAIR_SYSTEMS or not lines:
        return Top(leader, leader, None, "", by_system[leader])
    return min(lines, key=lambda t: (-t.rides, t.system, t.code or ""))


@cache
def _distances() -> dict[tuple[str, str], float]:
    """Kilometers between stations, either way round."""
    out: dict[tuple[str, str], float] = {}
    for d in read_distances():
        km = d.route_km or d.straight_km
        out[d.from_id, d.to_id] = km
        out.setdefault((d.to_id, d.from_id), km)
    return out


def _miles(rows: Iterable[tuple]) -> dict[str, float]:
    known = _distances()
    out: dict[str, float] = defaultdict(float)
    for op, _mode, _route, start, end, _month, rides, _first in rows:
        if op != LYFT_BIKE and start != end and (start, end) in known:
            out[op] += known[start, end] * MILES_PER_KM * rides
    return dict(out)


def _bill(
    year: str,
    rides: Sequence[Ride],
    buckets: Sequence[AggregateBucket],
    purchases: Sequence[Purchase],
    savings: TransferSavings,
) -> Bill | None:
    total = round(sum(b.total_fare for b in buckets if b.period.startswith(year)), 2)
    if total <= 0:
        return None
    count: Counter[str] = Counter()
    fares: dict[str, float] = defaultdict(float)
    for r in rides:
        if f"{r.ts:%Y}" == year:
            count[r.operator] += 1
            fares[r.operator] += r.fare
    lines: list[tuple[str, int | None, float]] = [
        (op, count[op], fares[op]) for op in fares
    ]
    lines.sort(key=lambda line: (-line[2], -(line[1] or 0), line[0]))
    for kind, label in (("pass", "Passes"), ("adjustment", "Adjustments")):
        amount = sum(p.amount for p in purchases if p.kind == kind)
        if round(amount, 2):
            lines.append((label, None, amount))
    return Bill(lines, total, savings)


# --- Transit type -------------------------------------------------------------


def _share(part: int, whole: int) -> str:
    """'More than a third', for the start of a sentence."""
    ratio = part / whole
    if ratio == 1:
        return "All"
    if ratio >= 0.9:
        return "Nearly all"
    for least, words in (
        (3 / 4, "three quarters"),
        (2 / 3, "two thirds"),
        (1 / 2, "half"),
        (1 / 3, "a third"),
        (1 / 4, "a quarter"),
        (1 / 5, "a fifth"),
    ):
        if ratio >= least:
            return f"{'More than ' if ratio > least else ''}{words}".capitalize()
    return f"{part:,}"


def _clock(ts: datetime) -> str:
    return f"{ts.hour % 12 or 12}:{ts:%M} {'am' if ts.hour < 12 else 'pm'}"


def _where(ride: Ride) -> str:
    """'on the 38 Geary', or 'on BART'."""
    name = line_name(ride.operator, ride.route) if ride.route else None
    if ride.operator not in PAIR_SYSTEMS and ride.route and name:
        return f"on the {ride.route} {name}"
    return f"on {'the ferry' if ride.operator in FERRIES else ride.operator}"


Test = Callable[[Ride], bool]


def _by_hour(rides: Sequence[Ride], lit: Test) -> list[Bar]:
    """Rides by hour, from 4 am so that a late night reads as one."""
    labels = {6: "6 am", 12: "noon", 18: "6 pm", 0: "midnight"}
    return [
        Bar(labels.get(hour, ""), *_split([r for r in rides if r.ts.hour == hour], lit))
        for hour in [*range(4, 24), *range(4)]
    ]


def _by_weekday(rides: Sequence[Ride], lit: Test) -> list[Bar]:
    return [
        Bar(
            calendar.day_abbr[day],
            *_split([r for r in rides if r.ts.weekday() == day], lit),
        )
        for day in range(7)
    ]


def _by_month(rides: Sequence[Ride], lit: Test) -> list[Bar]:
    return [
        Bar(
            calendar.month_abbr[month][0],
            *_split([r for r in rides if r.ts.month == month], lit),
        )
        for month in range(1, 13)
    ]


def _split(rides: Sequence[Ride], lit: Test) -> tuple[int, int]:
    return len(rides), sum(1 for r in rides if lit(r))


def transit_type(
    rides: Sequence[Ride], days: Mapping[date, int], systems: int, top: Top
) -> TransitType:
    """What sets this rider apart: the trait furthest past what's ordinary."""
    total = len(rides)

    def late(r: Ride) -> bool:
        return r.ts.hour >= 20 or r.ts.hour < 4

    def early(r: Ride) -> bool:
        return 4 <= r.ts.hour < 8

    def weekend(r: Ride) -> bool:
        return r.ts.weekday() >= 5

    def rush(r: Ride) -> bool:
        return not weekend(r) and (6 <= r.ts.hour < 10 or 15 <= r.ts.hour < 19)

    def on_top(r: Ride) -> bool:
        if r.operator != top.system:
            return False
        return top.code is None or (r.route or "").strip().upper() == top.code

    def everything(_r: Ride) -> bool:
        return True

    top_name = f"the {top.code}" if top.code else top.system
    regular = TransitType(
        "REGULAR",
        "You keep showing up",
        f"You rode on {len(days)} different days.",
        _by_month(rides, everything),
    )
    if not total:
        return regular

    # sign, who counts, the share of rides that makes a type of it, bars, words
    traits: list[tuple[str, Test, float, Callable, str, str]] = [
        ("OWL", late, 0.25, _by_hour, "You ride late", "started after 8 pm"),
        ("EARLY BIRD", early, 0.25, _by_hour, "You ride early", "started before 8 am"),
        ("COMMUTER", rush, 0.6, _by_hour, "Like clockwork", "were at rush hour"),
        (
            "WEEKENDER",
            weekend,
            0.42,
            _by_weekday,
            "You live for the weekend",
            "were on a Saturday or Sunday",
        ),
        (
            "CONNECTOR",
            lambda r: r.transfer,
            0.35,
            _by_month,
            "One ride leads to another",
            "were transfers",
        ),
        (
            "SEA LEGS",
            lambda r: r.operator in FERRIES,
            0.2,
            _by_month,
            "You take the scenic route",
            "were on a ferry",
        ),
        (
            "ON RAILS",
            lambda r: r.operator in TRAINS,
            0.8,
            _by_month,
            "You stick to the tracks",
            "were on a train",
        ),
    ]
    if top.system != LYFT_BIKE:
        words = f"were on {top_name}"
        traits.append(("LOCAL", on_top, 0.45, _by_month, "You know your line", words))
    scored = []
    for trait in traits:
        lit = sum(1 for r in rides if trait[1](r))
        scored.append((lit / total / trait[2], lit, trait))
    # The first of equals wins, so the order above matters.
    score, lit, (sign, test, _least, bars, headline, words) = max(
        scored, key=lambda s: s[0]
    )
    if systems / 6 >= max(score, 1):
        return TransitType(
            "EXPLORER",
            "You get around",
            f"You rode {systems} different transit systems.",
            _by_month(rides, everything),
        )
    if score < 1:
        return regular
    note: tuple[str, ...] = (f"That’s {lit:,} of your {total:,} rides.",)
    if lit == total:
        note = ("Every single one.",)
    if sign == "OWL":
        last = max(rides, key=lambda r: ((r.ts.hour - 4) % 24, r.ts.minute))
        note = _when("latest", last)
    elif sign == "EARLY BIRD":
        first = min(rides, key=lambda r: ((r.ts.hour - 4) % 24, r.ts.minute))
        note = _when("earliest", first)
    return TransitType(
        sign,
        headline,
        f"{_share(lit, total)} of your rides {words}.",
        bars(rides, test),
        note,
    )


def _when(which: str, ride: Ride) -> tuple[str, str]:
    day = f"{ride.ts:%B} {ride.ts.day}"
    return f"Your {which}: {_clock(ride.ts)} on {day},", f"{_where(ride)}."


# Driving miles from San Francisco, as two lines for the card.
_AS_FAR_AS: tuple[tuple[int, str, str], ...] = (
    (50, "That’s farther than", "San Francisco to San Jose."),
    (75, "That’s farther than", "San Francisco to Santa Cruz."),
    (90, "That’s farther than", "San Francisco to Sacramento."),
    (120, "That’s farther than", "San Francisco to Monterey."),
    (220, "That’s farther than", "San Francisco to Reno."),
    (385, "That’s farther than", "San Francisco to Los Angeles."),
    (505, "That’s farther than", "San Francisco to San Diego."),
    (
        525,
        "That’s San Francisco to San Diego,",
        "with enough left over to reach Tijuana.",
    ),
    (640, "That’s farther than", "San Francisco to Portland."),
    (815, "That’s farther than", "San Francisco to Seattle."),
    (960, "That’s farther than", "San Francisco to Vancouver."),
    (1270, "That’s farther than", "San Francisco to Denver."),
    (2150, "That’s farther than", "San Francisco to Chicago."),
    (2920, "That’s farther than", "San Francisco to New York."),
    (5840, "That’s San Francisco to New York", "and all the way back."),
)


def as_far_as(miles: float) -> tuple[str, str]:
    """A trip about that long. ``miles`` is at least ``MIN_MILES``."""
    return next(
        (first, second) for least, first, second in _AS_FAR_AS[::-1] if miles >= least
    )
