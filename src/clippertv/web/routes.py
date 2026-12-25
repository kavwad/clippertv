"""FastAPI routes for ClipperTV dashboard."""

from __future__ import annotations

import dataclasses
import hashlib
import json
from collections import defaultdict
from collections.abc import Iterable
from datetime import UTC, date, datetime, timedelta

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from clippertv.analytics.categories import collapse_categories, kept_categories
from clippertv.analytics.comparison import align_riders
from clippertv.analytics.routes import summarize as summarize_routes
from clippertv.analytics.routes import top_route
from clippertv.analytics.summary import (
    compare_totals,
    compute_summary,
    covered_through,
    last_month_end,
    month_to_date,
)
from clippertv.analytics.transfers import TransferSavings, transfer_savings
from clippertv.config import LOCAL_TZ, config
from clippertv.data.domain import AggregateBucket
from clippertv.data.models import ClipperCard, User
from clippertv.data.queries import Freshness, QueryLayer, RideFilter, to_yearly
from clippertv.data.user_store import UserStore
from clippertv.derive.modes import LYFT_BIKE
from clippertv.ingest.bankcard import due_for_upload
from clippertv.web.auth import all_cards, require_auth, visible_cards
from clippertv.web.deps import get_queries, get_user_store
from clippertv.web.rides import panel_context
from clippertv.web.templating import local_date as _local_date
from clippertv.web.templating import make_templates
from clippertv.web.templating import short_day as _short_date

router = APIRouter()
templates = make_templates()

RIDER_COLORS = ["#0099CC", "#00A55E", "#FDB813", "#BA0C2F", "#6C6C6C", "#4DD0E1"]


def user_accounts(cards: list[ClipperCard] = Depends(visible_cards)) -> list[str]:
    """Account numbers of the signed-in user's cards."""
    return [c.account_number for c in cards]


def _dashboard_context(
    user: User, cards: list[ClipperCard], ql: QueryLayer, fresh: Freshness
) -> dict:
    """Build template context for the authenticated user.

    Everything the page shows is rendered into it, charts' data, the rides
    panel and the tables included, so it loads in one request. Each query
    is a round trip to the database, so the few here are batched, and ``ql``
    is a snapshot that remembers them until the next rebuild.
    """
    keep = user.display_categories
    rider = user.public_label
    accounts = [c.account_number for c in cards]

    base = {"rider": rider, "stats": None, "has_cards": bool(accounts)}
    base["version"] = fresh.version
    base["pending"] = fresh.pending
    raw_monthly = ql.monthly_by_category(accounts)
    keep = kept_categories(raw_monthly, keep=keep)
    monthly = collapse_categories(raw_monthly, keep=keep)
    if not monthly:
        return base

    # The page's totals are transit. Lyft Bike rides are named beside them,
    # and counted in them only for someone with nothing else.
    bike_only = all(b.category == LYFT_BIKE for b in raw_monthly if b.count)
    counted = raw_monthly
    counted_accounts = accounts
    bikes: list[AggregateBucket] = []
    if not bike_only:
        counted = [b for b in raw_monthly if b.category != LYFT_BIKE]
        bikes = [b for b in raw_monthly if b.category == LYFT_BIKE]
        counted_accounts = [c.account_number for c in cards if c.kind != "lyft"]
    counted_monthly = collapse_categories(counted, keep=keep)

    # Current and previous month for summary: months with rides, so a pass
    # bought on the 1st doesn't make an empty month "this month".
    all_periods = sorted({b.period for b in counted if b.count}) or sorted(
        {b.period for b in counted}
    )
    current_period = all_periods[-1]
    prev_period = all_periods[-2] if len(all_periods) > 1 else None

    current_buckets = [b for b in counted_monthly if b.period == current_period]
    prev_buckets = (
        [b for b in counted_monthly if b.period == prev_period] if prev_period else []
    )
    recent_date = fresh.most_recent_date if bike_only else fresh.newest_transit_ride
    as_of = _local_date(fresh.as_of) if fresh.as_of else None
    through = mtd = None
    if as_of:
        through = covered_through(as_of, _iso_date(fresh.newest_ride))
        # A bank card's ride can be newer than the last Clipper fetch: the
        # headline counts every transit ride the page shows.
        newest = _iso_date(recent_date) or through
        mtd = month_to_date(current_period, max(as_of, newest), max(through, newest))

    most_used_count = 0
    most_used_mode = "N/A"
    if current_buckets:
        top = max(current_buckets, key=lambda b: b.count)
        most_used_count = top.count
        most_used_mode = top.category

    month_start = date.fromisoformat(f"{current_period}-01")
    next_month = (month_start + timedelta(days=32)).replace(day=1)
    banks = [c for c in cards if c.kind == "bank"]
    bank_days = {
        c.account_number: _local_date(c.uploaded_at) if c.uploaded_at else date.min
        for c in banks
    }
    bank_behind = any(
        day < next_month - timedelta(days=1) for day in bank_days.values()
    )
    if mtd or (prev_period and bank_behind):
        # Something doesn't cover the whole month: the month is under way, or
        # a bank card's last upload came before it ended. Each source is
        # compared with the same days of last month, as far as it goes.
        prev_start = mtd.prev_start if mtd else date.fromisoformat(f"{prev_period}-01")
        others = [a for a in counted_accounts if a not in bank_days]
        others_day = mtd.through if mtd else next_month
        now_totals, *before = ql.totals_by_group(
            [(counted_accounts, month_start, next_month)]
            + [
                (group, prev_start, last_month_end(month_start, prev_start, day))
                for group, day in [
                    (others, others_day),
                    *(([a], day) for a, day in bank_days.items()),
                ]
                if group
            ]
        )
        prev_totals = (sum(n for n, _ in before), sum(cost for _, cost in before))
        stats = compare_totals(
            now_totals,
            prev_totals,
            most_used_mode=most_used_mode,
            most_recent_date=recent_date,
        )
    else:
        stats = compute_summary(
            current_buckets,
            prev_buckets,
            most_recent_date=recent_date,
        )

    recent_dt = datetime.strptime(current_period, "%Y-%m")
    year_str = str(recent_dt.year)

    this_year = [b for b in to_yearly(counted) if b.period == year_str]
    yearly_trip_total = sum(b.count for b in this_year)
    yearly_cost_total = round(sum(b.total_fare for b in this_year))

    month_saved, year_saved = _transfer_savings(
        ql, accounts, current_period, mtd.end if mtd else None
    )

    route_rows = ql.route_counts(accounts)
    counted_rows = [r for r in route_rows if bike_only or r[0] != LYFT_BIKE]
    stats_dict = dataclasses.asdict(stats)
    stats_dict["year"] = year_str
    stats_dict["previous"] = _format_period(prev_period) if prev_period else None
    stats_dict["so_far"] = mtd is not None
    this_month = datetime.now(LOCAL_TZ).strftime("%Y-%m")
    stats_dict["month_phrase"] = (
        "this month" if current_period == this_month else f"in {recent_dt:%B}"
    )
    if mtd:
        stats_dict["previous"] = mtd.prev_start.strftime("%B")
        stats_dict["previous_short"] = mtd.prev_start.strftime("%b")
    elif prev_period:
        stats_dict["previous_short"] = datetime.strptime(prev_period, "%Y-%m").strftime(
            "%b"
        )
    else:
        stats_dict["previous_short"] = None
    stats_dict["through"] = _short_date(through) if through else None
    stats_dict["sources"] = _sources(cards, fresh, through)
    stats_dict["most_recent_month"] = recent_dt.strftime("%B")
    stats_dict["month_short"] = recent_dt.strftime("%b")
    stats_dict["most_recent_month_is_january"] = recent_dt.month == 1

    return {
        **base,
        **panel_context(user, cards, ql, buckets=raw_monthly),
        **_table_context(user, raw_monthly),
        "charts": {
            "trips": _buckets_to_chartjs(monthly, value="count"),
            "costs": _buckets_to_chartjs(monthly, value="fare"),
        },
        "stats": stats_dict,
        # Someone with only Lyft Bike rides gets "Name's rides", not "transit".
        "bike_only": bike_only,
        "bike_month": _bike_totals(bikes, current_period),
        "bike_year": _bike_totals(bikes, year_str),
        "most_used_count": most_used_count,
        "saved_month": month_saved,
        "saved_year": year_saved,
        "yearly_trip_total": yearly_trip_total,
        "yearly_cost_total": yearly_cost_total,
        "routes": summarize_routes(route_rows),
        "top_route": top_route(counted_rows, current_period),
        "current_period": current_period,
        "color_map": config.transit_categories.color_map,
    }


@router.get("/", response_class=HTMLResponse)
def dashboard(
    request: Request,
    user: User = Depends(require_auth),
    cards: list[ClipperCard] = Depends(all_cards),
    ql: QueryLayer = Depends(get_queries),
    store: UserStore = Depends(get_user_store),
):
    """Render the main dashboard page."""
    shown = [c for c in cards if not c.hidden]
    if not user.credentials_encrypted and not shown:
        # Signed in at Cloudflare but has neither connected Clipper nor
        # uploaded a bank card's trips. (Someone who disconnected Clipper
        # keeps their cards and their dashboard.)
        return RedirectResponse("/settings", status_code=303)
    accounts = [c.account_number for c in shown]
    fresh = ql.freshness(accounts)
    ql = ql.snapshot(fresh.rebuilt)
    ctx = _dashboard_context(user, shown, ql, fresh)
    ctx["user"] = user
    if ctx["stats"] is None:
        # Hidden cards count: "no rides found" is only for an account without.
        ctx["has_cards"] = bool(cards)
    notices = _notices(user, shown, store)
    ctx |= notices
    ctx["banners"] = _notices_key(user, notices)
    ctx["import_state"] = import_state(user)
    if ctx["import_state"]:
        back_to = ql.first_period(accounts)
        ctx["back_to"] = back_to
        ctx["back_to_label"] = (
            datetime.strptime(back_to, "%Y-%m").strftime("%B %Y") if back_to else None
        )
    return templates.TemplateResponse(request, "dashboard.html", ctx)


def _notices(user: User, cards: list[ClipperCard], store: UserStore) -> dict:
    """What the dashboard's banners ask of the rider (partials/banners.html)."""
    notices: dict = {
        "race_asks": [v.other_label for v in store.get_incoming_invites(user)]
    }
    now = datetime.now(UTC).replace(tzinfo=None)
    if names := [c.card_name for c in due_for_upload(cards, now)]:
        notices["bank_nudge"] = {
            "month": (now.replace(day=1) - timedelta(days=1)).strftime("%B"),
            "cards": " and ".join(
                [", ".join(names[:-1]), names[-1]] if len(names) > 1 else names
            ),
        }
    return notices


def _notices_key(user: User, notices: dict) -> str:
    """Changes whenever the banners would say something else."""
    said = json.dumps([user.needs_reauth, notices], sort_keys=True)
    return hashlib.sha256(said.encode()).hexdigest()[:12]


def import_state(user: User) -> str | None:
    """Where a new user's first import stands: "running", "stalled", or None.

    Connected but never fetched means the first import is under way, unless
    Clipper has already failed it ("stalled"; the morning run tries again).
    None once any fetch has succeeded, or before Clipper is connected.
    """
    if not user.credentials_encrypted or user.last_fetched_at is not None:
        return None
    return "stalled" if user.fetch_failures or user.needs_reauth else "running"


@router.get("/api/freshness")
def get_freshness(
    user: User = Depends(require_auth),
    cards: list[ClipperCard] = Depends(visible_cards),
    ql: QueryLayer = Depends(get_queries),
    store: UserStore = Depends(get_user_store),
):
    """Whether the rider's data has changed since the dashboard was rendered.

    The open dashboard polls this and updates when ``version`` moves: after
    the daily import, a bank-card upload's rebuild, or each month a first
    import adds. ``state`` and ``back_to`` follow a first import; ``pending``
    is an upload still waiting for its rebuild, so the page checks sooner.
    ``banners`` moves when there's something new to tell the rider, such as a
    friend asking to race.
    """
    accounts = [c.account_number for c in cards]
    state = import_state(user)
    fresh = ql.freshness(accounts)
    return {
        "version": fresh.version,
        "pending": fresh.pending,
        "state": state,
        "back_to": ql.first_period(accounts) if state else None,
        "banners": _notices_key(user, _notices(user, cards, store)),
    }


@router.get("/api/trips")
def get_trip_data(
    user: User = Depends(require_auth),
    accounts: list[str] = Depends(user_accounts),
    ql: QueryLayer = Depends(get_queries),
):
    """Return trip chart data as JSON for Chart.js."""
    keep = user.display_categories
    buckets = collapse_categories(ql.monthly_by_category(accounts), keep=keep)
    return _buckets_to_chartjs(buckets, value="count")


@router.get("/api/costs")
def get_cost_data(
    user: User = Depends(require_auth),
    accounts: list[str] = Depends(user_accounts),
    ql: QueryLayer = Depends(get_queries),
):
    """Return cost chart data as JSON for Chart.js."""
    keep = user.display_categories

    buckets = collapse_categories(ql.monthly_by_category(accounts), keep=keep)
    return _buckets_to_chartjs(buckets, value="fare")


@router.get("/api/comparison")
def get_comparison_data(
    user: User = Depends(require_auth),
    store: UserStore = Depends(get_user_store),
    ql: QueryLayer = Depends(get_queries),
):
    """Return comparison chart data as JSON for Chart.js.

    Compares monthly ride totals between the authenticated user and the
    people they've linked with (mutual, accepted shares only), one line per
    person summing all of that person's cards. The viewer is listed first.
    With no links yet, falls back to comparing the viewer's own cards, one
    line per card name. Transit is the top level; Lyft Bike is a race of its
    own under ``bike``, and a person keeps their color in both.
    """
    colors: dict[str, str] = {}
    transit = _comparison_chart(user, store, ql, colors, lyft=False)
    return {**transit, "bike": _comparison_chart(user, store, ql, colors, lyft=True)}


def _comparison_chart(
    user: User,
    store: UserStore,
    ql: QueryLayer,
    colors: dict[str, str],
    *,
    lyft: bool,
) -> dict:
    """One comparison chart's labels and datasets; ``colors`` is shared."""
    people = store.get_comparison_accounts(user.id, lyft=lyft)
    if not people:
        return {"labels": [], "datasets": []}

    rider_counts: dict[str, list[tuple[str, int]]] = {}
    # Alone, transit compares the rider's own cards (one Lyft Bike card each).
    if not lyft and [u.id for u, _ in people] == [user.id]:
        card_accounts: dict[str, list[str]] = defaultdict(list)
        for card in store.get_user_clipper_cards(user.id):
            if card.kind != "lyft":
                card_accounts[card.card_name].append(card.account_number)
        for name, accounts in card_accounts.items():
            rider_counts[name] = ql.monthly_trip_counts(accounts)
    else:
        for rider_user, accounts in people:
            label = _rider_label(rider_user, rider_counts)
            rider_counts[label] = ql.monthly_trip_counts(accounts)

    points = align_riders(rider_counts)
    if not points:
        return {"labels": [], "datasets": []}

    periods = sorted({p.period for p in points})
    labels = [_format_period(p) for p in periods]
    datasets = []

    for name in rider_counts:
        color = colors.setdefault(name, RIDER_COLORS[len(colors) % len(RIDER_COLORS)])
        rider_points = {p.period: p.count for p in points if p.rider_name == name}
        datasets.append(
            {
                "label": name,
                "data": [rider_points.get(p, 0) for p in periods],
                "borderColor": color,
                "backgroundColor": color,
                "fill": False,
                "tension": 0.3,
            }
        )

    return {"labels": labels, "datasets": datasets}


@router.get("/partials/tables", response_class=HTMLResponse)
def get_table_html(
    request: Request,
    user: User = Depends(require_auth),
    accounts: list[str] = Depends(user_accounts),
    ql: QueryLayer = Depends(get_queries),
):
    """Return pre-rendered table HTML for HTMX swap."""
    return templates.TemplateResponse(
        request,
        "partials/tables.html",
        _table_context(user, ql.monthly_by_category(accounts)),
    )


def _table_context(user: User, raw_monthly: list[AggregateBucket]) -> dict:
    """Build table data from the user's monthly totals."""
    keep = user.display_categories
    monthly = collapse_categories(raw_monthly, keep=keep)
    yearly = collapse_categories(to_yearly(raw_monthly), keep=keep)

    return {
        "yearly_trips": _buckets_to_table(yearly, "count"),
        "yearly_costs": _buckets_to_table(yearly, "fare"),
        "monthly_trips": _buckets_to_table(monthly, "count"),
        "monthly_costs": _buckets_to_table(monthly, "fare"),
    }


# --- Helpers ---


def _bike_totals(bikes: list[AggregateBucket], period: str) -> tuple[int, int] | None:
    """Lyft Bike (rides, dollars) in a 'YYYY' or 'YYYY-MM', None without rides."""
    mine = [b for b in bikes if b.period.startswith(period)]
    rides = sum(b.count for b in mine)
    return (rides, round(sum(b.total_fare for b in mine))) if rides else None


def _transfer_savings(
    ql: QueryLayer, accounts: list[str], period: str, until: date | None
) -> tuple[TransferSavings, TransferSavings]:
    """Transfer savings in ``period`` ('YYYY-MM') and its year, up to ``until``.

    Rides from the year before are read too, for the fares compared against.
    """
    month_start = date.fromisoformat(f"{period}-01")
    month_end = until or (month_start + timedelta(days=32)).replace(day=1)
    year_start = month_start.replace(month=1)
    rides = ql.rides(
        accounts,
        RideFilter(start=year_start.replace(year=year_start.year - 1), end=month_end),
        limit=100_000,
    )
    return (
        transfer_savings(rides, month_start, month_end),
        transfer_savings(rides, year_start, month_end),
    )


def _sources(
    cards: list[ClipperCard], fresh: Freshness, through: date | None
) -> list[tuple[str, str]]:
    """Each source of rides and how current it is, for a rider with several.

    The Clipper import covers whole days, a bank card is as fresh as its last
    upload, and for Lyft Bike all we know is the newest ride we were sent.
    """
    sources: list[tuple[str, str]] = []
    clipper = [c for c in cards if c.kind == "clipper"]
    if clipper and through:
        name = "Clipper cards" if len(clipper) > 1 else "Clipper card"
        sources.append((name, f"Through {_short_date(through)}"))
    for c in cards:
        if c.kind == "bank":
            day = _local_date(c.uploaded_at) if c.uploaded_at else None
            text = f"Updated {_short_date(day)}" if day else "No upload yet"
            sources.append((c.card_name, text))
    bike = _iso_date(fresh.newest_bike_ride)
    if bike:
        sources.append((LYFT_BIKE, f"Last ride {_short_date(bike)}"))
    return sources if len(sources) > 1 else []


def _iso_date(day: str | None) -> date | None:
    return date.fromisoformat(day) if day else None


def _rider_label(user: User, taken: Iterable[str]) -> str:
    """Chart label for a person, unique among labels already taken.

    Uses the public label (display name or email local part), never the full
    email; duplicates get a numeric suffix.
    """
    used = set(taken)
    base = user.public_label
    label, n = base, 2
    while label in used:
        label, n = f"{base} ({n})", n + 1
    return label


def _format_period(period: str) -> str:
    """'2026-03' -> 'Mar 2026', '2026' -> '2026'."""
    try:
        dt = datetime.strptime(period, "%Y-%m")
        return dt.strftime("%b %Y")
    except ValueError:
        return period


def _pivot_buckets(
    buckets: list[AggregateBucket],
    value: str,
) -> tuple[dict[str, dict[str, float]], list[str]]:
    """Group buckets into a period->category->value dict,
    preserving category order."""
    by_period: dict[str, dict[str, float]] = defaultdict(dict)
    seen: set[str] = set()
    categories: list[str] = []
    for b in buckets:
        if b.category not in seen:
            seen.add(b.category)
            categories.append(b.category)
        by_period[b.period][b.category] = b.total_fare if value == "fare" else b.count
    return by_period, categories


def _buckets_to_chartjs(
    buckets: list[AggregateBucket],
    *,
    value: str,
) -> dict:
    """Convert AggregateBuckets to Chart.js format."""
    by_period, categories = _pivot_buckets(buckets, value)
    periods = sorted(by_period.keys())
    labels = [_format_period(p) for p in periods]

    datasets = []
    for cat in categories:
        color = config.transit_categories.get_color(cat)
        data = [by_period[p].get(cat, 0) for p in periods]
        if value == "fare":
            data = [round(v, 2) for v in data]
        datasets.append(
            {
                "label": cat,
                "data": data,
                "backgroundColor": color,
            }
        )

    return {"labels": labels, "periods": periods, "datasets": datasets}


def _buckets_to_table(
    buckets: list[AggregateBucket],
    value_type: str,
) -> dict:
    """Convert AggregateBuckets to table format for the frontend."""
    by_period, categories = _pivot_buckets(buckets, value_type)
    periods = sorted(by_period.keys(), reverse=True)
    columns = ["Period"] + categories
    data = []
    for p in periods:
        record: dict[str, str | int] = {"label": _format_period(p), "period": p}
        for cat in categories:
            val = by_period[p].get(cat, 0)
            if value_type == "fare":
                record[cat] = f"${val:.0f}" if val else "-"
            else:
                record[cat] = int(val) if val else "-"
        data.append(record)

    return {"columns": columns, "data": data}
