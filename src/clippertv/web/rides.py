"""Rides feed: the signed-in user's boardings, newest first, with filters.

``/api/rides`` returns them as JSON; ``/partials/rides`` renders the feed panel
for HTMX. Both take the same filters, so a chart bar, a table cell or a stop
in the feed can open the rides behind it:

- ``period``: ``YYYY-MM``, ``YYYY``, a day, or ``week:`` and its first day
- ``category``: a chart category; ``Other`` is every mode the charts fold away
- ``location``: a stop, matched against where a ride started or ended
- ``card``: one of the user's account numbers
- ``line``: a line, as ``operator:code`` ("Muni:7", "AC Transit:6"); a bare
  code is Muni's
- ``trip``: two station ids, ``a|b``, taken in either direction
- ``cursor``: where the previous page ended (``next_cursor`` from it)

The panel's filter form sends ``year`` and ``month`` instead of ``period``.
The panel opens with ``TABLE_ROWS`` rides, like every list on the dashboard.
With no filters those are recent rides: only the last two days that had any.
"Load more" goes on from there.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import HTMLResponse

from clippertv.analytics.categories import kept_categories
from clippertv.analytics.news import ride_tags
from clippertv.analytics.routes import PAIR_SYSTEMS, station_name, trip_name
from clippertv.analytics.transfers import discounted_transfer
from clippertv.config import LOCAL_TZ, config
from clippertv.data.domain import AggregateBucket, Purchase, Ride
from clippertv.data.models import ClipperCard, User
from clippertv.data.queries import QueryLayer, RideFilter
from clippertv.derive.build import BIKE_ACCOUNT_PREFIX, BIKE_RESERVATION
from clippertv.derive.modes import (
    LYFT_BIKE,
    MUNI_BUS,
    NO_LINE,
    csv_muni_route,
    line_name,
)
from clippertv.web.auth import require_auth, visible_cards
from clippertv.web.deps import get_queries
from clippertv.web.templating import MORE_ROWS, TABLE_ROWS, make_templates

router = APIRouter()
templates = make_templates()

RECENT_DAYS = 2  # days that had rides, not calendar days
MAX_ROWS = 100
OTHER = "Other"
ALL_TRANSIT = "All transit"  # what the page's totals count: not Lyft Bike
WEEK = "week:"  # a period that is the week from a day
# Route values that name no line.
_NO_ROUTE = NO_LINE
_MUNI_MODES = ("Muni", "Cable Car")


@dataclass(frozen=True)
class Filters:
    """What the user asked to see, as given in the query string."""

    period: str | None = None
    category: str | None = None
    location: str | None = None
    card: str | None = None
    operator: str | None = None
    station: str | None = None
    line: str | None = None
    trip: str | None = None

    def params(self, **extra: str | None) -> str:
        """Query string for these filters plus ``extra``, skipping blanks."""
        values = {
            "period": self.period,
            "category": self.category,
            "location": self.location,
            "card": self.card,
            "operator": self.operator,
            "station": self.station,
            "line": self.line,
            "trip": self.trip,
            **extra,
        }
        return urlencode({k: v for k, v in values.items() if v})

    @property
    def any(self) -> bool:
        return bool(
            self.period
            or self.category
            or self.location
            or self.card
            or self.operator
            or self.station
            or self.line
            or self.trip
        )


def period_span(period: str) -> tuple[date, date]:
    """'2026-03' -> (Mar 1, Apr 1); '2026' -> (Jan 1 2026, Jan 1 2027).

    Also a day, '2026-03-05', and the week from one, 'week:2026-03-01'.
    """
    try:
        if period.startswith(WEEK):
            start = date.fromisoformat(period.removeprefix(WEEK))
            return start, start + timedelta(days=7)
        if len(period) == 10:
            start = date.fromisoformat(period)
            return start, start + timedelta(days=1)
        if len(period) == 4:
            year = int(period)
            return date(year, 1, 1), date(year + 1, 1, 1)
        start = date.fromisoformat(f"{period}-01")
        return start, (start + timedelta(days=32)).replace(day=1)
    except (ValueError, OverflowError):  # the last days there are, in 9999
        raise HTTPException(400, "period must be a year, month, week or day") from None


def _period_label(period: str) -> str:
    if len(period) == 4:
        return period
    if len(period) >= 10:
        day = date.fromisoformat(period.removeprefix(WEEK))
        label = f"{day:%B} {day.day}, {day.year}"
        return f"Week of {label}" if period.startswith(WEEK) else label
    return datetime.strptime(period, "%Y-%m").strftime("%B %Y")


def _parse_cursor(cursor: str | None) -> tuple[str, int] | None:
    if not cursor:
        return None
    ts, _, ride_id = cursor.rpartition("|")
    try:
        datetime.fromisoformat(ts)
        return ts, int(ride_id)
    except ValueError:
        raise HTTPException(400, "bad cursor") from None


def _cursor(ride: Ride) -> str:
    return f"{ride.ts.isoformat()}|{ride.id}"


@dataclass(frozen=True)
class Page:
    filters: Filters
    rides: list[Ride]
    next_cursor: str | None
    cards: dict[str, str]  # account -> card name, for the user's visible cards
    where: RideFilter
    accounts: list[str]


def _page(
    user: User,
    cards: list[ClipperCard],
    ql: QueryLayer,
    filters: Filters,
    cursor: str | None,
    limit: int,
) -> Page:
    names = {c.account_number: c.card_name for c in cards}
    accounts = list(names)
    if filters.card:
        if filters.card not in names:
            raise HTTPException(404, "No such card")
        accounts = [filters.card]

    start = end = None
    if filters.period:
        start, end = period_span(filters.period)
    modes: list[str] = []
    exclude: list[str] = []
    if filters.category == OTHER:
        exclude = kept_categories(ql.monthly_by_category(list(names)))
    elif filters.category == ALL_TRANSIT:
        exclude = [LYFT_BIKE]
    elif filters.category:
        modes = [filters.category]
    where = RideFilter(
        start=start,
        end=end,
        modes=modes,
        exclude_modes=exclude,
        location=filters.location,
        operator=None if filters.category else filters.operator,
        station=filters.station,
        line=_parse_line(filters.line),
        trip=_parse_trip(filters.trip),
    )
    rides = ql.rides(accounts, where, before=_parse_cursor(cursor), limit=limit + 1)
    more = len(rides) > limit
    rides = rides[:limit]
    return Page(
        filters=filters,
        rides=rides,
        next_cursor=_cursor(rides[-1]) if more else None,
        cards=names,
        where=where,
        accounts=accounts,
    )


def _filters(
    period: str | None = Query(None, max_length=15),
    category: str | None = Query(None, max_length=60),
    location: str | None = Query(None, max_length=120),
    card: str | None = Query(None, max_length=40),
    operator: str | None = Query(None, max_length=60),
    station: str | None = Query(None, max_length=80),
    line: str | None = Query(None, max_length=60),
    trip: str | None = Query(None, max_length=120),
    year: str | None = Query(None, max_length=4),
    month: str | None = Query(None, max_length=2),
) -> Filters:
    if not period and year:
        period = f"{year}-{month}" if month else year
    return Filters(
        period=period or None,
        category=category or None,
        location=(location or "").strip() or None,
        card=card or None,
        operator=(operator or "").strip() or None,
        station=(station or "").strip() or None,
        line=(line or "").strip() or None,
        trip=(trip or "").strip() or None,
    )


def _parse_line(value: str | None) -> tuple[str, str] | None:
    """'AC Transit:6' -> ('AC Transit', '6'); a bare '7' is Muni's."""
    if not value:
        return None
    op, _, code = value.rpartition(":")
    return (op or "Muni", code.strip().upper())


def _parse_trip(value: str | None) -> tuple[str, str] | None:
    a, sep, b = (value or "").partition("|")
    if not (sep and a and b):
        return None
    return (a, b)


def _recent(page: Page) -> Page:
    """Trim an unfiltered first page to the last few days that had rides."""
    days: list[date] = []
    kept: list[Ride] = []
    for r in page.rides:
        day = r.ts.date()
        if day not in days:
            if len(days) == RECENT_DAYS:
                break
            days.append(day)
        kept.append(r)
    if len(kept) == len(page.rides):
        return page
    return replace(page, rides=kept, next_cursor=_cursor(kept[-1]))


@router.get("/api/rides")
def rides_json(
    user: User = Depends(require_auth),
    cards: list[ClipperCard] = Depends(visible_cards),
    ql: QueryLayer = Depends(get_queries),
    filters: Filters = Depends(_filters),
    cursor: str | None = None,
    limit: int = Query(MORE_ROWS, ge=1, le=MAX_ROWS),
):
    """Rides newest first, ``limit`` at a time; pass ``next_cursor`` for more."""
    page = _page(user, cards, ql, filters, cursor, limit)
    return {
        "rides": [
            {
                "id": r.id,
                "card": page.cards.get(r.account_number),
                "account_number": r.account_number,
                "time": r.ts.isoformat(),
                "time_known": r.source != "manual",
                "operator": r.operator,
                "mode": r.mode,
                "route": _route(r),
                "line": _line(r),
                "from": r.location,
                "to": r.end_location,
                "fare": round(r.fare, 2),
                "fare_estimated": r.fare_estimated,
                "transfer": r.transfer,
                "journey": r.journey,
                "source": r.source,
            }
            for r in page.rides
        ],
        "next_cursor": page.next_cursor,
    }


@router.get("/partials/rides", response_class=HTMLResponse)
def rides_partial(
    request: Request,
    user: User = Depends(require_auth),
    cards: list[ClipperCard] = Depends(visible_cards),
    ql: QueryLayer = Depends(get_queries),
    filters: Filters = Depends(_filters),
    cursor: str | None = None,
    day: str | None = Query(None, max_length=10),
):
    """The rides panel, or with ``cursor`` just the next page of its list.

    ``day`` is the last day the page before showed, so a day split across
    pages gets one heading.
    """
    ql = ql.snapshot(ql.rebuilt())
    if cursor:
        page = _page(user, cards, ql, filters, cursor, MORE_ROWS)
        ctx = _list(page, ql, filters, last_day=day)
        return templates.TemplateResponse(request, "partials/ride_items.html", ctx)
    ctx = panel_context(user, cards, ql, filters)
    return templates.TemplateResponse(request, "partials/rides.html", ctx)


def panel_context(
    user: User,
    cards: list[ClipperCard],
    ql: QueryLayer,
    filters: Filters | None = None,
    *,
    buckets: list[AggregateBucket] | None = None,
) -> dict:
    """Everything ``partials/rides.html`` shows: the first page and the panel.

    The dashboard renders the unfiltered panel into the page itself, passing
    the monthly ``buckets`` it already has so they aren't read twice.
    """
    filters = filters or Filters()
    page = _page(user, cards, ql, filters, None, TABLE_ROWS)
    if not filters.any:
        page = _recent(page)
    ctx = _list(page, ql, filters, last_day=None)
    ctx.update(_panel(page, ql, filters, buckets))
    return ctx


def _list(
    page: Page, ql: QueryLayer, filters: Filters, *, last_day: str | None
) -> dict:
    """One page of the ride list and the link to the next."""
    # Firsts among all the rider's rides, whatever the list is filtered to.
    tags = ride_tags(ql.route_counts(list(page.cards)))
    items = _items(page, tags, last_day=last_day)
    return {
        "items": items,
        "more_url": (
            "/partials/rides?"
            + filters.params(cursor=page.next_cursor, day=items[-1]["day"])
            if page.next_cursor and items
            else None
        ),
    }


def _panel(
    page: Page,
    ql: QueryLayer,
    filters: Filters,
    buckets: list[AggregateBucket] | None,
) -> dict:
    """Heading, totals and passes for the panel around the list."""
    title = [
        part
        for part in (
            filters.category,
            filters.operator if not filters.category else None,
            _line_title(filters.line),
            _trip_title(filters.trip),
            station_name(filters.station) if filters.station else None,
            filters.location,
            page.cards.get(filters.card) if filters.card else None,
        )
        if part
    ]
    ctx: dict = {
        "filtered": filters.any,
        "title": ", ".join(title) if title else "Rides",
        "period_label": _period_label(filters.period) if filters.period else None,
        "total": None,
        "passes": [],
    }
    ctx["form"] = _form(page, ql, filters, buckets)
    if not filters.any:
        ctx["title"] = "Recent rides"
        return ctx

    count, fares = ql.ride_totals(page.accounts, page.where)
    ctx["total"] = {"count": count, "fares": fares}
    # A pass isn't for one stop, line or system's rides.
    whole = replace(filters, period=None, category=None, card=None)
    if not whole.any and (filters.period or filters.category == ALL_TRANSIT):
        start, end = (
            period_span(filters.period) if filters.period else (date.min, date.max)
        )
        bought = [
            p
            for p in ql.purchases(page.accounts, start, end)
            if _purchase_in(p, filters.category, page.where.exclude_modes)
            # Spend, but nothing a rider thinks of as ride history.
            and p.product != BIKE_RESERVATION
        ]
        ctx["passes"] = _pass_lines(bought, each=bool(filters.period))
    return ctx


def _pass_lines(bought: list[Purchase], *, each: bool) -> list[tuple[str, str, float]]:
    """Passes and adjustments as (name, note, dollars): ``each`` with its day, or
    for a whole history one line per kind."""
    names = [
        p.product or ("Pass" if p.kind == "pass" else "Adjustment") for p in bought
    ]
    if each:
        return [
            (name, f"{p.ts:%b} {p.ts.day}", p.amount)
            for name, p in zip(names, bought, strict=True)
        ]
    count = Counter(names)
    total: dict[str, float] = defaultdict(float)
    for name, p in zip(names, bought, strict=True):
        total[name] += p.amount
    return [(name, f"× {count[name]}", amount) for name, amount in total.items()]


_MONTHS = [(f"{m:02d}", date(2000, m, 1).strftime("%B")) for m in range(1, 13)]


def _form(
    page: Page,
    ql: QueryLayer,
    filters: Filters,
    buckets: list[AggregateBucket] | None,
) -> dict:
    """Choices and current values for the panel's filter controls."""
    if buckets is None:
        buckets = ql.monthly_by_category(list(page.cards))
    counts: dict[str, int] = {}
    for b in buckets:
        counts[b.category] = counts.get(b.category, 0) + b.count
    modes = [m for m, n in sorted(counts.items(), key=lambda kv: -kv[1]) if n]
    if LYFT_BIKE in modes and len(modes) > 1:
        modes.insert(0, ALL_TRANSIT)
    category = filters.category
    operator = filters.operator
    if not category and operator and operator in modes:
        category = operator
        operator = None
    if category and category not in modes:
        modes.append(category)
    period = (filters.period or "").removeprefix(WEEK)
    return {
        "modes": modes,
        "years": sorted({b.period[:4] for b in buckets}, reverse=True),
        "months": _MONTHS,
        "stops": [s for s in ql.ride_stops(list(page.cards)) if _stop(s)],
        "cards": page.cards if len(page.cards) > 1 else {},
        "category": category or "",
        "year": period[:4],
        "month": period[5:7],
        "location": filters.location or "",
        "card": filters.card or "",
        "operator": operator or "",
        "station": filters.station or "",
        "line": filters.line or "",
        "trip": filters.trip or "",
    }


def _purchase_in(p: Purchase, category: str | None, others: Sequence[str]) -> bool:
    """Whether a pass belongs under the chart category that was tapped.

    The charts file a Muni pass under the Muni mode ridden most that month,
    so it shows under any Muni category.
    """
    if not category:
        return True
    if category in (OTHER, ALL_TRANSIT):
        return p.category not in others
    if p.category == MUNI_BUS and category.startswith(_MUNI_MODES):
        return True
    return p.category == category


# --- Presenting rides ---


def _route(r: Ride) -> str | None:
    """The line's number or letter, when the ride has one worth showing.

    Muni statement rows also carry codes that aren't lines (subway stations
    like "POW"); those are left out.
    """
    route = (r.route or "").strip()
    if route.upper() in _NO_ROUTE:
        return None
    if r.operator == "Muni" and line_name("Muni", route) is None:
        return None
    return route


def _line_title(value: str | None) -> str | None:
    """'Muni 7 Haight/Noriega', 'AC Transit 6': the line filter's heading."""
    line = _parse_line(value)
    if not line:
        return None
    op, code = line
    return " ".join(p for p in (op, code, line_name(op, code)) if p)


def _trip_title(value: str | None) -> str | None:
    trip = _parse_trip(value)
    return trip_name(*trip) if trip else None


def _line(r: Ride) -> str | None:
    """The line's name ("Haight/Noriega"), shown after its number."""
    route = _route(r)
    return (line_name(r.operator, route) or None) if route else None


# Where Clipper files Muni taps it has no stop for: 2023-25 CSV rows on every
# card, at every hour, put hundreds of boardings at this one outer-Sunset stop.
_PLACEHOLDER_STOPS = {"Ortega St & 48th Ave (15828)"}


def _stop(name: str | None) -> str | None:
    """A stop worth showing: not blank, not a placeholder like 'SFM bus' or
    the '9999' Clipper puts where it has no stop or line."""
    name = (name or "").strip()
    if (
        not name
        or name.lower().endswith(" bus")
        or name in _PLACEHOLDER_STOPS
        or name.upper() in _NO_ROUTE
    ):
        return None
    return name


def _unknown(r: Ride) -> str | None:
    """What to say where the line or stops would be, when Clipper gave none.

    A Muni ride with a stop but no line still says so; elsewhere a stop is enough.
    """
    if r.operator == "Muni":
        return "Unknown line" if _line(r) is None else None
    if _route(r) or _stop(r.location) or _stop(r.end_location):
        return None
    return "Unknown route" if r.operator in PAIR_SYSTEMS else "Unknown line"


def _clock(ts: datetime) -> str:
    """'8:12a', '12:05p'."""
    hour = ts.hour % 12 or 12
    return f"{hour}:{ts.minute:02d}{'a' if ts.hour < 12 else 'p'}"


def _day_label(day: date, today: date) -> str:
    if day == today:
        return "Today"
    label = f"{day:%a}, {day:%b} {day.day}"
    return label if day.year == today.year else f"{label}, {day.year}"


def _fare(r: Ride) -> tuple[str, str | None, str | None]:
    """Fare text, full note, and short pill note: transfers and $0 rides say so.

    Only a boarding that could have had a transfer discount is called a
    transfer: before regional transfers began, a BART ride after Muni was
    simply a full fare.
    """
    if discounted_transfer(r) and r.fare == 0:
        return "Free", "Free transfer", "Xfer"
    if discounted_transfer(r):
        return f"${r.fare:,.2f}", "Discounted transfer", "Xfer"
    if r.fare == 0:
        return "$0", "No fare charged", None
    return f"${r.fare:,.2f}", None, None


def _items(
    page: Page,
    tags: dict[tuple[str, datetime], str],
    *,
    last_day: str | None,
    today: date | None = None,
) -> list:
    """Rows for the template: one per ride, each saying if it starts a day."""
    today = today or datetime.now(LOCAL_TZ).date()
    non_bike_cards = [a for a in page.cards if not a.startswith(BIKE_ACCOUNT_PREFIX)]
    show_card = len(non_bike_cards) > 1 and not page.filters.card
    items = []
    prev = last_day
    for r in page.rides:
        day = r.ts.date().isoformat()
        fare, note, short_note = _fare(r)
        is_xfer = discounted_transfer(r)
        line = _line(r)
        # The CSV puts a Muni line's name where the stop would be.
        names_line = (line is not None and csv_muni_route(r.location) == r.route) or (
            r.operator != "Muni" and bool(r.route) and r.location == r.route
        )
        if r.source == "manual":
            note = "Added manually" if note is None else f"{note}, added manually"
            short_note = short_note or "Manual"
        if r.fare_estimated:
            note = "Estimated fare"
            short_note = "Est."
        raw_card = page.cards.get(r.account_number)
        is_bike_acct = r.account_number.startswith(BIKE_ACCOUNT_PREFIX)
        # Hide card when redundant: filtered to one card, only one transit card,
        # Lyft Bike pseudo-account, or a card named identically to its mode.
        card = (
            raw_card
            if show_card and not is_bike_acct and raw_card and raw_card != r.mode
            else None
        )
        day_label = _day_label(r.ts.date(), today)
        items.append(
            {
                "day": day,
                "day_label": day_label if day != prev else None,
                "day_full": day_label,
                "time": _clock(r.ts) if r.source != "manual" else None,
                "operator": r.operator,
                "mode": r.mode,
                "route": _route(r),
                "line": line,
                "line_filter": f"{r.operator}:{_route(r)}" if _route(r) else None,
                "unknown": _unknown(r),
                "color": config.transit_categories.get_color(r.mode),
                "start": None if names_line else _stop(r.location),
                "end": _stop(r.end_location),
                "fare": fare,
                "note": note,
                "short_note": short_note,
                "first": (
                    tags.get((r.operator, r.ts)) if r.source != "manual" else None
                ),
                "is_xfer": is_xfer,
                "estimated": r.fare_estimated,
                "transfer": r.transfer,
                "card": card,
            }
        )
        prev = day
    return items
