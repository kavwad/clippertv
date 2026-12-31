"""FastAPI routes for ClipperTV dashboard."""

from __future__ import annotations

import dataclasses
import hashlib
import json
from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from datetime import UTC, date, datetime, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, Response
from pydantic import Field

from clippertv.analytics.categories import collapse_categories, kept_categories
from clippertv.analytics.comparison import (
    Span,
    align_riders,
    full_months,
    months_between,
    viewer_window,
)
from clippertv.analytics.news import latest_news
from clippertv.analytics.recap import open_years
from clippertv.analytics.routes import (
    Collection,
    Place,
    RouteSummary,
    clipper_systems,
    places,
    reach_system,
    top_route,
)
from clippertv.analytics.routes import summarize as summarize_routes
from clippertv.analytics.standings import (
    CURRENT_DAYS,
    Racer,
    Standing,
    all_time,
    headline_period,
    live_month,
    passes,
    standing,
)
from clippertv.analytics.streaks import headline_streaks
from clippertv.analytics.summary import (
    compare_totals,
    compute_summary,
    covered_through,
    last_month_end,
    month_to_date,
)
from clippertv.analytics.transfers import transfer_savings
from clippertv.config import LOCAL_TZ, EnvConfig, config
from clippertv.data.db import read_all
from clippertv.data.domain import AggregateBucket
from clippertv.data.models import ClipperCard, User
from clippertv.data.queries import Freshness, QueryLayer, RideFilter, to_yearly
from clippertv.data.user_store import People, Sharing, UserStore
from clippertv.derive.modes import LYFT_BIKE
from clippertv.ingest.bankcard import due_for_upload
from clippertv.scheduler.first_import import still_checking
from clippertv.scheduler.service import HISTORY_START
from clippertv.web.auth import all_cards, require_auth, visible_cards
from clippertv.web.deps import get_queries, get_user_store
from clippertv.web.race_routes import own_race_url
from clippertv.web.rider_colors import rider_color
from clippertv.web.rides import ALL_TRANSIT, panel_context
from clippertv.web.templating import agency_color, make_templates
from clippertv.web.templating import local_date as _local_date
from clippertv.web.templating import short_day as _short_date

router = APIRouter()
templates = make_templates()


def user_accounts(cards: list[ClipperCard] = Depends(visible_cards)) -> list[str]:
    """Account numbers of the signed-in user's cards."""
    return [c.account_number for c in cards]


def dashboard_context(
    user: User,
    cards: list[ClipperCard],
    ql: QueryLayer,
    fresh: Freshness,
    people: list[tuple[User, list[ClipperCard]]],
) -> dict:
    """Build template context for the authenticated user.

    ``people`` are the user and their friends, or nobody without friends.

    Everything the page shows is rendered into it, charts' data, the rides
    panel and the tables included, so it loads in one request. Each query
    is a round trip to the database, so the few here are batched, and ``ql``
    is a snapshot that remembers them until the next rebuild.
    """
    rider = user.public_label
    accounts = [c.account_number for c in cards]

    base = {"rider": rider, "stats": None, "has_cards": bool(accounts)}
    base["version"] = fresh.version
    base["pending"] = fresh.pending or catch_up_state(user) == "running"
    raw_monthly = ql.monthly_by_category(accounts)
    keep = kept_categories(raw_monthly)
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

    most_used_mode = "N/A"
    if current_buckets:
        most_used_mode = max(current_buckets, key=lambda b: b.count).category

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
    if import_state(user):
        before = f"{mtd.prev_start:%Y-%m}" if mtd else prev_period
        if before and before <= all_periods[0]:
            # A first import has only part of last month so far, or none of it.
            stats_dict["previous"] = stats_dict["previous_short"] = None
            stats_dict["trip_diff"] = stats_dict["cost_diff"] = None
    stats_dict["month_short"] = recent_dt.strftime("%b")
    stats_dict["most_recent_month_is_january"] = recent_dt.month == 1

    days = ql.rides_by_day(counted_accounts)
    streak, best_streak = headline_streaks(
        [day for day, _ in days],
        through or _iso_date(recent_date) or datetime.now(LOCAL_TZ).date(),
    )

    routes = summarize_routes(route_rows)
    # A first import's totals are only part of the picture: no places yet.
    racing = [] if import_state(user) else people
    race = _standings(
        user, racing, ql, current_period, [b.period for b in counted], bike_only
    )
    news = []
    if through and user.news_from and not import_state(user):
        months = Counter()
        for b in counted:
            months[b.period] += b.count
        news = latest_news(
            counted_rows,
            days=days,
            months=months,
            reach=routes.collections if routes else [],
            systems=(routes.systems, routes.systems_total) if routes else (0, 0),
            since=_local_date(user.news_from),
            through=through,
            seen=user.news_seen,
            passes=race["passes"],
        )

    views = _top_views(
        ql,
        accounts=accounts,
        others=[a for a in counted_accounts if a not in bank_days],
        bank_days=bank_days,
        counted=counted,
        bikes=bikes,
        rows=counted_rows,
        stats=stats_dict,
        race=race,
        period=current_period,
        until=mtd.end if mtd else next_month,
        covered=through,
        everything=LYFT_BIKE if bike_only else ALL_TRANSIT,
        importing=bool(import_state(user)),
    )

    today = datetime.now(LOCAL_TZ).date()
    recaps = [] if import_state(user) else open_years(route_rows, today)

    trips_chart = _activity_chart(monthly, as_of, value="count")
    trips_chart["firsts"] = [p for p, place in race["places"].items() if place.first]

    return {
        **base,
        **panel_context(user, cards, ql, buckets=raw_monthly),
        **_table_context(raw_monthly),
        "charts": {
            "trips": trips_chart,
            "costs": _activity_chart(monthly, as_of, value="fare"),
        },
        "race": race,
        "race_url": own_race_url(user),
        "stats": stats_dict,
        # Someone with only Lyft Bike rides gets "Name's rides", not "transit".
        "bike_only": bike_only,
        "views": views,
        "bike_recent": _rode_lately(bikes, current_period),
        "routes": routes,
        "news": news,
        "recaps": recaps,
        "recap_year": _new_recap(recaps, today, user.news_seen),
        "streak": streak,
        "best_streak": best_streak,
        "months_ridden": len(all_periods),
        "all_rides": sum(b.count for b in counted),
        "first_month": datetime.strptime(all_periods[0], "%Y-%m").strftime("%B %Y"),
        "current_period": current_period,
        # What makes the rides list match a transit total (partials/rides.html).
        "totals_filter": {"category": ALL_TRANSIT} if bikes else {},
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
    if request.headers.get("sec-fetch-mode") == "navigate":  # not the page's own
        _import_seen(user, store)
    shown = [c for c in cards if not c.hidden]
    accounts = [c.account_number for c in shown]
    fresh, sharing, people, known = read_now(user, shown, ql, store)
    ql = ql.snapshot(fresh.rebuilt)
    ctx = dashboard_context(user, shown, ql, fresh, people)
    ctx["user"] = user
    ctx["hidden_cards"] = cards if cards and not shown else []
    if ctx["stats"] is None:
        # Hidden cards count: "no rides found" is only for an account without.
        ctx["has_cards"] = bool(cards)
        ctx["clipper_cards"] = sum(c.kind == "clipper" for c in cards)
        now = datetime.now(UTC).replace(tzinfo=None)
        ctx["still_checking"] = still_checking(user, now)
    # Friends with nothing to count yet: linked, so say why they're not racing.
    racing = {p.id for p, _ in people if not import_state(p)}
    waiting = [v.other_label for v in sharing.links if v.other_id not in racing]
    ctx["waiting_friends"] = waiting
    ctx["has_friends"] = bool(sharing.links)
    ctx["people"] = known
    notices = _notices(user, shown, sharing, known)
    ctx |= notices
    ctx["banners"] = _notices_key(user, notices)
    ctx["import_state"] = import_state(user)
    ctx["catch_up"] = catch_up_state(user)
    if ctx["catch_up"] and user.last_fetched_at:
        ctx["catch_up_from"] = _short_date(_local_date(user.last_fetched_at))
    if ctx["import_state"]:
        back_to = ql.first_period(accounts)
        ctx["back_to"] = back_to
        ctx["import_line"] = _import_line(back_to, _today())
        ctx["back_to_label"] = (
            datetime.strptime(back_to, "%Y-%m").strftime("%B %Y") if back_to else None
        )
    return templates.TemplateResponse(request, "dashboard.html", ctx)


def _import_line(back_to: str | None, today: date) -> dict:
    """How far back a first import has reached, as percent along the line
    from today to the start of Clipper's history, with a stop per year."""
    whole = (today - HISTORY_START).days

    def at(day: date) -> int:
        return max(0, min(100, round(100 * (today - day).days / whole)))

    years = [y for y in range(today.year, HISTORY_START.year - 1, -1)]
    return {
        "at": at(date.fromisoformat(f"{back_to}-01")) if back_to else 0,
        "stops": [{"label": y, "at": at(date(y, 1, 1))} for y in years],
    }


def read_now(
    user: User, cards: list[ClipperCard], ql: QueryLayer, store: UserStore
) -> tuple[Freshness, Sharing, list[tuple[User, list[ClipperCard]]], People]:
    """What a page can't remember from last time, in one round trip.

    How current the rider's data is, their invites, who they race (the rider
    with ``cards``, the ones they show, then their friends), and who they may
    know.
    """
    accounts = [c.account_number for c in cards]
    fresh, shares, people, theirs, known = read_all(
        ql.conn,
        ql.freshness_read(accounts),
        *store.sharing_reads(user),
        store.friends_cards_read(user),
        store.people_read(user),
    )
    sharing = store.sharing_from(user, shares, people)
    return (
        fresh,
        sharing,
        store.racing_from(user, cards, shares, people, theirs),
        store.people_from(user, sharing, known),
    )


def _notices(
    user: User, cards: list[ClipperCard], sharing: Sharing, known: People
) -> dict:
    """What the dashboard's banners ask of the rider (partials/banners.html)."""
    notices: dict = {
        "race_asks": [
            {"id": v.share.id, "name": v.other_label, "email": v.other_email}
            for v in sharing.incoming
            if v.share.kind == "ask"
        ],
        "race_started": [
            {
                "id": v.share.id,
                "name": v.other_label,
                "by_link": v.share.kind == "link",
            }
            for v in sharing.news_for(user)
        ],
    }
    # Asked once, of riders with rides: the list is under their standings.
    if user.name_shown is None and cards and not import_state(user):
        notices["names_ask"] = known.total
    now = datetime.now(UTC).replace(tzinfo=None)
    if names := [c.card_name for c in due_for_upload(cards, now)]:
        notices["bank_nudge"] = {
            "month": (now.replace(day=1) - timedelta(days=1)).strftime("%B"),
            "due": [
                {"id": c.id, "name": c.card_name} for c in due_for_upload(cards, now)
            ],
            # Nothing else they'd ride on: no rides on it means no rides.
            "only_card": all(c.kind == "lyft" or c.card_name in names for c in cards)
            and len(names) == 1,
            "cards": " and ".join(
                [", ".join(names[:-1]), names[-1]] if len(names) > 1 else names
            ),
        }
    return notices


def _notices_key(user: User, notices: dict) -> str:
    """Changes whenever the banners would say something else."""
    said = json.dumps(
        [user.needs_reauth, catch_up_state(user), notices], sort_keys=True
    )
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


CATCH_UP_TAKES = timedelta(minutes=30)  # at most: Modal stops it then


def catch_up_state(user: User) -> str | None:
    """Where the fetch started by a new Clipper password stands.

    "running" until its rides are on the dashboard, "late" if it failed (the
    morning run tries again), or None.
    """
    if not (user.catch_up_at and user.last_fetched_at and user.credentials_encrypted):
        return None
    if user.needs_reauth:
        return None  # the password banner says what to do
    fetched = user.last_fetched_at >= user.catch_up_at
    if user.fetch_failures and not fetched:
        return "late"
    if datetime.now(UTC).replace(tzinfo=None) - user.catch_up_at < CATCH_UP_TAKES:
        return "running"
    return None if fetched else "late"


def _banners(
    request: Request, user: User, cards: list[ClipperCard], store: UserStore
) -> Response:
    """The dashboard's banners as they stand after the rider acted on one."""
    shares, people, known = read_all(
        store.client, *store.sharing_reads(user), store.people_read(user)
    )
    sharing = store.sharing_from(user, shares, people)
    notices = _notices(user, cards, sharing, store.people_from(user, sharing, known))
    return templates.TemplateResponse(
        request, "partials/banners.html", {"user": user, **notices}
    )


@router.post("/race-asks/{share_id}", response_class=HTMLResponse)
def answer_race_ask(
    request: Request,
    share_id: str,
    answer: Literal["accept", "decline"] = Form(...),
    user: User = Depends(require_auth),
    cards: list[ClipperCard] = Depends(visible_cards),
    store: UserStore = Depends(get_user_store),
):
    """Answer a friend's ask to race from the dashboard's banner."""
    asks = {
        v.share.id for v in store.get_sharing(user).incoming if v.share.kind == "ask"
    }
    accepted = False
    if share_id in asks:
        if answer == "accept":
            accepted = store.accept_invite(user, share_id)
        else:
            store.remove_share(user, share_id)
    response = _banners(request, user, cards, store)
    # The standings open once every ask is answered (dashboard.js).
    answered = {"accepted": accepted, "left": len(asks - {share_id})}
    response.headers["HX-Trigger-After-Settle"] = json.dumps(
        {"race-answered": answered}
    )
    return response


@router.post("/race-started/seen", response_class=HTMLResponse)
def seen_race_started(
    request: Request,
    ids: list[Annotated[str, Field(max_length=60)]] = Form(..., max_length=50),
    look: bool = Form(False),
    user: User = Depends(require_auth),
    cards: list[ClipperCard] = Depends(visible_cards),
    store: UserStore = Depends(get_user_store),
):
    """Close the notice that a race started; ``look`` opens the standings."""
    store.mark_told(user, ids)
    response = _banners(request, user, cards, store)
    if look:
        response.headers["HX-Trigger-After-Settle"] = "race-opened"
    return response


@router.post("/bank-cards/{card_id}/no-rides", response_class=HTMLResponse)
def no_bank_rides(
    request: Request,
    card_id: str,
    user: User = Depends(require_auth),
    cards: list[ClipperCard] = Depends(visible_cards),
    store: UserStore = Depends(get_user_store),
):
    """No rides on a bank card last month: as good as an upload on the 1st."""
    now = datetime.now(UTC).replace(tzinfo=None)
    if card_id in {c.id for c in due_for_upload(cards, now)}:
        first = datetime(now.year, now.month, 1, tzinfo=LOCAL_TZ)
        store.mark_uploaded(card_id, first.astimezone(UTC))
        cards = [c for c in store.get_user_clipper_cards(user.id) if not c.hidden]
    return _banners(request, user, cards, store)


def _import_seen(user: User, store: UserStore) -> None:
    """Note, once, that someone saw their first import finished.

    Otherwise they're emailed that it is (``mail/rules.py``).
    """
    if user.import_done_at and not user.import_seen_at and not EnvConfig.PREVIEW:
        store.mark_import_seen(user.id, datetime.now(UTC))


@router.get("/api/freshness")
def get_freshness(
    away: bool = False,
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
    friend asking to race. ``away`` says nobody has touched the page lately.
    """
    if not away:
        _import_seen(user, store)
    accounts = [c.account_number for c in cards]
    state = import_state(user)
    fresh, sharing, _people, known = read_now(user, cards, ql, store)
    return {
        "version": fresh.version,
        "pending": fresh.pending or catch_up_state(user) == "running",
        "state": state,
        "back_to": ql.first_period(accounts) if state else None,
        "banners": _notices_key(user, _notices(user, cards, sharing, known)),
    }


@router.post("/news/seen", response_class=HTMLResponse)
def dismiss_news(
    request: Request,
    user: User = Depends(require_auth),
    store: UserStore = Depends(get_user_store),
    keys: list[Annotated[str, Field(max_length=120)]] = Form(..., max_length=50),
):
    """Close the news strip; what it showed isn't shown again."""
    store.dismiss_news(user, keys)
    return templates.TemplateResponse(request, "partials/news.html", {"news": []})


@router.get("/api/trips")
def get_trip_data(
    user: User = Depends(require_auth),
    accounts: list[str] = Depends(user_accounts),
    ql: QueryLayer = Depends(get_queries),
):
    """Return trip chart data as JSON for Chart.js."""
    buckets = collapse_categories(ql.monthly_by_category(accounts))
    fetched = ql.freshness(accounts).as_of
    return _activity_chart(
        buckets, _local_date(fetched) if fetched else None, value="count"
    )


@router.get("/api/costs")
def get_cost_data(
    user: User = Depends(require_auth),
    accounts: list[str] = Depends(user_accounts),
    ql: QueryLayer = Depends(get_queries),
):
    """Return cost chart data as JSON for Chart.js."""
    buckets = collapse_categories(ql.monthly_by_category(accounts))
    fetched = ql.freshness(accounts).as_of
    return _activity_chart(
        buckets, _local_date(fetched) if fetched else None, value="fare"
    )


@router.get("/api/comparison")
def get_comparison_data(
    user: User = Depends(require_auth),
    cards: list[ClipperCard] = Depends(visible_cards),
    store: UserStore = Depends(get_user_store),
    ql: QueryLayer = Depends(get_queries),
):
    """Return comparison chart data as JSON for Chart.js.

    Compares monthly ride totals between the authenticated user and the
    people they've linked with (mutual, accepted shares only), one line per
    person summing all of that person's cards. The viewer is listed first.
    Transit is the top level; Lyft Bike is a race of its own under ``bike``,
    and a person keeps their color in both. With no friend who has cards there
    is nobody to compare with: no lines, and ``friends`` is false.

    Only complete months the viewer's own data covers are compared, and a line
    is null, not zero, outside what that person's data covers.
    """
    people = store.get_comparison_cards(user, cards)
    friends = any(person.id != user.id for person, _ in people)
    nothing = {"labels": [], "datasets": []}
    if not friends:
        return {**nothing, "bike": nothing, "friends": False}
    rides = ql.monthly_rides_by_card(
        sorted({c.account_number for _, cards in people for c in cards})
    )
    transit = _race(user, people, rides, lyft=False)
    bike = _race(user, people, rides, lyft=True)
    if (transit.viewer_rode or bike.viewer_rode) and not (transit.own or bike.own):
        # Their first month isn't over: there is nothing to compare yet.
        return {**nothing, "bike": nothing, "friends": True}
    colors = _race_colors(user, transit.counts, bike.counts)
    return {
        **_race_chart(transit, viewer_window(transit.own, bike.own), colors),
        "bike": _race_chart(bike, viewer_window(bike.own, transit.own), colors),
        "friends": True,
        "me": _rider_label(user, {}),
    }


def _race_colors(user: User, *races: Iterable[str]) -> dict[str, str]:
    """A color for everyone in these races, the same one in each.

    The first is the viewer's, even when they aren't in the first race.
    """
    own = _rider_label(user, {})
    names = dict.fromkeys([own, *(name for race in races for name in race)])
    return {name: rider_color(i) for i, name in enumerate(names)}


def _standings(
    user: User,
    people: list[tuple[User, list[ClipperCard]]],
    ql: QueryLayer,
    current_period: str,
    months: Sequence[str],
    lyft: bool,
) -> dict:
    """Where the rider stands among friends, for each spot that says so.

    ``places`` has their standing in each of ``months`` and its year, where
    there is one. ``headline`` goes with ``current_period``'s ride count, and
    ``boards`` are the month and year on the Race tab, ``passes`` who
    they changed places with this month, and ``won`` last month's standing if
    they came first in it. Transit is raced,
    or Lyft Bike (``lyft``) for a rider with nothing else, like the totals.
    """
    race: dict = {
        "friends": len(people) > 1,
        "places": {},
        "headline": None,
        "year": None,
        "boards": [],
        "all_time": None,
        "passes": [],
        "won": None,
    }
    today = _today()
    racers = (
        _racers(user, people, ql, lyft=lyft, today=today) if race["friends"] else []
    )
    if len(racers) < 2:
        return race

    def place(period: str) -> Standing | None:
        return standing(racers, period, today)

    headline = place(headline_period(racers, current_period, today))
    under_way = live_month(racers, today)
    for month in sorted(set(months)):
        # Too early to call: the headline still has last month's result.
        early = month == under_way != headline_period(racers, month, today)
        if not early and (found := place(month)):
            race["places"][month] = found
    for year in sorted({m[:4] for m in months}):
        if found := place(year):
            race["places"][year] = found
    # In January this year is the same race as this month: show last year's.
    year = int(current_period[:4]) - current_period.endswith("-01")
    race["headline"] = headline
    race["year"] = race["places"].get(current_period[:4])
    # Like the switch at the top: not for someone with nothing before this year.
    if min(months) < str(year):
        race["all_time"] = all_time(s for p, s in race["places"].items() if len(p) == 7)
    race["passes"] = passes(racers, today)
    last_month = race["places"].get(f"{today.replace(day=1) - timedelta(days=1):%Y-%m}")
    race["won"] = last_month if last_month and last_month.won else None
    race["boards"] = [b for b in (headline, place(str(year))) if b]
    return race


def period_places(
    user: User,
    people: list[tuple[User, list[ClipperCard]]],
    ql: QueryLayer,
    periods: Iterable[str],
    *,
    lyft: bool,
    today: date | None = None,
) -> dict[str, Standing]:
    """The rider's standing among friends in each of ``periods`` ('YYYY'
    or 'YYYY-MM') that has one."""
    if len(people) < 2 or import_state(user):
        return {}
    today = today or _today()
    racers = _racers(user, people, ql, lyft=lyft, today=today)
    found = {period: standing(racers, period, today) for period in periods}
    return {period: place for period, place in found.items() if place}


def transit_racers(
    user: User,
    people: list[tuple[User, list[ClipperCard]]],
    ql: QueryLayer,
    today: date,
) -> list[Racer]:
    """Everyone in the transit race, for ``standing()``; empty while the
    rider's first import runs."""
    if import_state(user):
        return []
    return _racers(user, people, ql, lyft=False, today=today)


def _racers(
    user: User,
    people: list[tuple[User, list[ClipperCard]]],
    ql: QueryLayer,
    *,
    lyft: bool,
    today: date,
) -> list[Racer]:
    """Everyone in one race (see ``_race``), the viewer first if they're in it.

    A friend whose first import is still running isn't in it yet.
    """
    accounts = sorted({c.account_number for _, cards in people for c in cards})
    rides = ql.monthly_rides_by_card(accounts)
    # Someone current can still be in last month's race for its last days.
    start = (today - timedelta(days=CURRENT_DAYS)).replace(day=1)
    daily = ql.daily_rides_by_card(accounts, start)
    races = [_people_racing(people, lyft=kind) for kind in (False, True)]
    colors = _race_colors(user, *races)
    racers = []
    for name, (person, cards) in races[lyft].items():
        if import_state(person):
            continue
        counts = _monthly_rides(rides, [c.account_number for c in cards])
        fetched = _fetched_day(person, cards)
        days: Counter[date] = Counter()
        for card in cards:
            days.update(daily.get(card.account_number, {}))
        # Neither what happened before they linked nor a friend's import is news.
        began = [_local_date(t) for t in (person.linked_at, person.news_from) if t]
        racers.append(
            Racer(
                name=name,
                color=colors[name],
                rides=dict(counts),
                span=full_months(_ridden(counts), fetched, today),
                fetched=fetched,
                me=person.id == user.id,
                id=person.id[:8],
                days=days,
                since=max(began, default=None),
            )
        )
    return racers


def _people_racing(
    people: list[tuple[User, list[ClipperCard]]], *, lyft: bool
) -> dict[str, tuple[User, list[ClipperCard]]]:
    """By chart label, the people with cards for this race, and those cards."""
    racing: dict[str, tuple[User, list[ClipperCard]]] = {}
    for person, cards in people:
        if kept := [c for c in cards if (c.kind == "lyft") == lyft]:
            racing[_rider_label(person, racing)] = person, kept
    return racing


@dataclasses.dataclass(frozen=True)
class _Race:
    """One race's monthly counts by line, the viewer's (if any) first."""

    counts: dict[str, list[tuple[str, int]]]
    spans: dict[str, Span]  # the complete months each line's data covers
    own: Span | None  # the same, for the viewer
    viewer_rode: bool


def _race(
    user: User,
    people: list[tuple[User, list[ClipperCard]]],
    rides: dict[str, dict[str, int]],
    *,
    lyft: bool,
) -> _Race:
    """The race between ``people``, from each card's ``rides`` by month.

    Transit and Lyft Bike are raced apart: only transit cards count, or with
    ``lyft`` only Lyft Bike ones.
    """
    racing = _people_racing(people, lyft=lyft)
    today = _today()
    counts: dict[str, list[tuple[str, int]]] = {}
    spans: dict[str, Span] = {}
    own, viewer_rode = None, False
    for label, (rider_user, cards) in racing.items():
        counts[label] = _monthly_rides(rides, [c.account_number for c in cards])
        ridden = _ridden(counts[label])
        span = full_months(ridden, _fetched_day(rider_user, cards), today)
        if span:
            spans[label] = span
        if rider_user.id == user.id:
            own, viewer_rode = span, bool(ridden)
    return _Race(counts, spans, own, viewer_rode)


def _monthly_rides(
    rides: dict[str, dict[str, int]], accounts: list[str]
) -> list[tuple[str, int]]:
    """These cards' boardings per month, summed, oldest month first."""
    months: Counter[str] = Counter()
    for account in accounts:
        months.update(rides.get(account, {}))
    return sorted(months.items())


def _ridden(counts: list[tuple[str, int]]) -> list[str]:
    """The months with rides, in order (a pass can put a zero in one)."""
    return sorted(period for period, count in counts if count)


def _fetched_day(user: User, cards: list[ClipperCard]) -> date | None:
    """When these cards' rides were last brought in, as far as we know.

    The last Clipper fetch, or the oldest upload for someone with only bank
    cards. None for Lyft Bike: all we know is the newest ride we were sent.
    """
    if any(c.kind == "clipper" for c in cards):
        fetched = user.last_fetched_at
    else:
        uploads = [c.uploaded_at for c in cards if c.kind == "bank" and c.uploaded_at]
        fetched = min(uploads, default=None)
    return _local_date(fetched) if fetched else None


def _race_chart(race: _Race, window: Span | None, colors: dict[str, str]) -> dict:
    """One race's labels and datasets for Chart.js."""
    periods, series = align_riders(race.counts, race.spans, window)
    datasets = []
    for name, data in series.items():
        color = colors[name]
        datasets.append(
            {
                "label": name,
                "data": data,
                "borderColor": color,
                "backgroundColor": color,
                "fill": False,
                "tension": 0.3,
            }
        )
    return {"labels": [_format_period(p) for p in periods], "datasets": datasets}


@router.get("/partials/table/{table_id}", response_class=HTMLResponse)
def get_whole_table(
    table_id: str,
    request: Request,
    user: User = Depends(require_auth),
    cards: list[ClipperCard] = Depends(visible_cards),
    ql: QueryLayer = Depends(get_queries),
    store: UserStore = Depends(get_user_store),
):
    """One of the dashboard's long tables with every row.

    The page itself carries only the first few rows of each: all of them were
    most of its size, and few visits look at the rest.
    """
    fresh, _sharing, people, _known = read_now(user, cards, ql, store)
    ctx = dashboard_context(user, cards, ql.snapshot(fresh.rebuilt), fresh, people)
    if ctx["stats"] is None:
        raise HTTPException(404, "No rides yet")
    # Each table, and whether it has a Race column.
    tables = {
        "yearly-trips": (ctx["yearly_trips"], True),
        "yearly-costs": (ctx["yearly_costs"], False),
        "monthly-trips": (ctx["monthly_trips"], True),
        "monthly-costs": (ctx["monthly_costs"], False),
    }
    if table_id not in tables and not (table_id == "routes-table" and ctx["routes"]):
        raise HTTPException(404, "No such table")
    return templates.TemplateResponse(
        request,
        "partials/whole_table.html",
        {**ctx, "table_id": table_id, "tables": tables},
    )


@router.get("/partials/reach", response_class=HTMLResponse)
def get_reach(
    request: Request,
    system: str = Query("", max_length=60),
    cards: list[ClipperCard] = Depends(visible_cards),
    ql: QueryLayer = Depends(get_queries),
):
    """What's left in "Your reach": a system's lines or stations, or with no
    system named, the systems themselves."""
    rows = ql.snapshot(ql.rebuilt()).route_counts([c.account_number for c in cards])
    routes = summarize_routes(rows)
    if not routes:
        raise HTTPException(404, "No rides yet")
    if system:
        found = next((c for c in routes.collections if c.system == system), None)
        if not found:
            raise HTTPException(404, "Not ridden yet")
        ctx = _system_reach(found)
    else:
        ctx = _all_systems(rows, routes)
    return templates.TemplateResponse(
        request, "partials/reach.html", {"system": system, **ctx}
    )


def _system_reach(c: Collection) -> dict:
    return {
        "title": c.label,
        "short": c.unit == "lines",  # tiles hold a line's number
        "ridden": places(c, c.ridden),
        "left": places(c, c.left),
        # Hundreds of docks aren't a list to finish: show the ones used.
        "finite": bool(c.total) and c.unit != "docks",
    }


def _all_systems(rows: list[tuple], routes: RouteSummary) -> dict:
    seen = {reach_system(row[0]): row[0] for row in rows}
    known = {c.system for c in routes.collections}
    every = [
        Place(
            None,
            name,
            {"operator": seen.get(name, name)},
            agency_color(name),
            name if name in known else None,
        )
        for name in sorted(clipper_systems(), key=str.lower)
    ]
    return {
        "title": "Transit systems",
        "ridden": [p for p in every if p.name in seen],
        "left": [p for p in every if p.name not in seen],
        "finite": True,
    }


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
        _table_context(ql.monthly_by_category(accounts)),
    )


def _table_context(raw_monthly: list[AggregateBucket]) -> dict:
    """Build table data from the user's monthly totals."""
    monthly = collapse_categories(raw_monthly)
    yearly = collapse_categories(to_yearly(raw_monthly))

    return {
        "yearly_trips": _buckets_to_table(yearly, "count"),
        "yearly_costs": _buckets_to_table(yearly, "fare"),
        "monthly_trips": _buckets_to_table(monthly, "count"),
        "monthly_costs": _buckets_to_table(monthly, "fare"),
    }


# --- Helpers ---


def _new_recap(recaps: list[int], today: date, seen: list[str]) -> int | None:
    """The recap the dashboard points to: the latest one, in December and
    January, until the rider closes the strip."""
    year = recaps[0] if recaps else 0
    current = year == today.year or (year == today.year - 1 and today.month == 1)
    return year if current and f"recap:{year}" not in seen else None


def _bike_totals(bikes: list[AggregateBucket], period: str) -> tuple[int, int] | None:
    """Lyft Bike (rides, dollars) in a 'YYYY' or 'YYYY-MM', None without rides."""
    mine = [b for b in bikes if b.period.startswith(period)]
    rides = sum(b.count for b in mine)
    return (rides, round(sum(b.total_fare for b in mine))) if rides else None


def _rode_lately(bikes: list[AggregateBucket], period: str) -> bool:
    """Whether there's a Lyft Bike ride in ``period`` ('YYYY-MM') or the month
    before. Everyone else sees transfer savings in the bikes' place."""
    before = date.fromisoformat(f"{period}-01") - timedelta(days=1)
    return any(b.count and b.period >= f"{before:%Y-%m}" for b in bikes)


ALL_TIME = "all"


def _top_views(
    ql: QueryLayer,
    *,
    accounts: list[str],
    others: list[str],
    bank_days: dict[str, date],
    counted: list[AggregateBucket],
    bikes: list[AggregateBucket],
    rows: list[tuple],
    stats: dict,
    race: dict,
    period: str,
    until: date,
    covered: date | None,
    everything: str,
    importing: bool,
) -> list[dict]:
    """The top of the dashboard for the month, the year and all time.

    ``counted`` are the buckets the totals count. January's year is the one
    that just ended, as on the Race tab: this one would only repeat the month.
    ``others`` are the accounts the totals count besides the bank cards, whose
    rides are known up to their last upload (``bank_days``). The month counts
    up to ``until``; the year goes on to ``covered``, the last day the data
    covers, which for someone who has stopped riding is months later.
    ``everything`` is the category that lists all the rides counted.
    """
    first = min(b.period for b in counted if b.count or b.total_fare)
    january = period.endswith("-01")
    year = str(int(period[:4]) - january)
    year_start = date(int(year), 1, 1)
    next_year = date(int(year) + 1, 1, 1)
    year_end = next_year if january else until
    if covered:
        year_end = min(max(year_end, covered + timedelta(days=1)), next_year)
    rides = ql.rides(accounts, RideFilter(end=until), limit=1_000_000)

    def view(key: str, label: str, prefix: str, start: date, end: date) -> dict:
        mine = [b for b in counted if b.period.startswith(prefix)]
        by_mode: Counter[str] = Counter()
        for b in mine:
            by_mode[b.category] += b.count
        mode, count = by_mode.most_common(1)[0] if by_mode else ("N/A", 0)
        return {
            "key": key,
            "label": label,
            # The rides list's filter: nothing for all time.
            "period": {"period": prefix} if prefix else {},
            # The rides behind its totals. Unfiltered, the list is only the
            # latest few.
            "all": {"period": prefix} if prefix else {"category": everything},
            "share": f"rides:{prefix or ALL_TIME}",
            "so_far": stats["so_far"] if key == "month" else False,
            "rides": sum(b.count for b in mine),
            "spent": round(sum(b.total_fare for b in mine)),
            "mode": mode,
            "mode_rides": count,
            "route": top_route(rows, prefix),
            "route_year": prefix[:4],
            "bike": _bike_totals(bikes, prefix),
            "bike_before": None,
            "saved": transfer_savings(rides, start, end),
            "race": None,
            "ride_diff": None,
            "cost_diff": None,
            "since": None,
        }

    month_name = datetime.strptime(period, "%Y-%m").strftime("%B")
    month = view("month", month_name, period, date.fromisoformat(f"{period}-01"), until)
    month["rides"] = stats["trips_this_month"]
    month["spent"] = round(stats["cost_this_month"])
    if stats["previous"] and first != period:  # a first month has nothing before it
        month["ride_diff"] = _signed(stats["trip_diff"], stats["trip_diff_text"])
        month["cost_diff"] = _signed(stats["cost_diff"], stats["cost_diff_text"])
        month["against"] = stats["previous_short"]
    if not month["bike"]:
        last_month = date.fromisoformat(f"{period}-01") - timedelta(days=1)
        if before := _bike_totals(bikes, f"{last_month:%Y-%m}"):
            month["bike_before"] = f"{before[0]:,} in {last_month:%B}"
    if race["headline"] and race["headline"].live:
        month["race"] = race["headline"]

    views = [month]
    if first <= f"{year}-12" and first != period:
        this = view("year", year, year, year_start, year_end)
        this["so_far"] = covered is not None and year_end < next_year
        this["race"] = race["places"].get(year)
        last_year = str(int(year) - 1)
        if first <= f"{last_year}-01" and not importing:
            # The same days last year, or all of it.
            last = year_end - timedelta(days=1)
            groups = [(others, last)] if others else []
            groups += [([a], min(day, last)) for a, day in bank_days.items()]
            then = ql.totals_by_group(
                [
                    (group, date(int(last_year), 1, 1), _year_before(day, year_start))
                    for group, day in groups
                ]
            )
            this["ride_diff"] = this["rides"] - sum(n for n, _ in then)
            this["cost_diff"] = this["spent"] - round(sum(cost for _, cost in then))
            this["against"] = last_year
        views.append(this)
    if first < f"{year}-01":
        ever = view(ALL_TIME, "All time", "", date.fromisoformat(f"{first}-01"), until)
        ever["led"] = race["all_time"]
        ever["since"] = datetime.strptime(first, "%Y-%m").strftime("%b %Y")
        views.append(ever)
    return views


def _year_before(covered: date, year_start: date) -> date:
    """Where to cut the year before, exclusive, for a source covering this one
    up to ``covered``: the same day, or nothing if it stops before this year."""
    before = year_start.replace(year=year_start.year - 1)
    if covered < year_start:
        return before
    if (covered.month, covered.day) == (2, 29):
        return date(before.year, 3, 1)
    return covered.replace(year=before.year) + timedelta(days=1)


def _signed(diff: float, direction: str) -> int:
    """``RiderSummary``'s difference as a number: up is positive."""
    return round(diff) if direction == "more" else -round(diff)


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


def _today() -> date:
    return datetime.now(LOCAL_TZ).date()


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


def _activity_chart(
    buckets: list[AggregateBucket], fetched: date | None, *, value: str
) -> dict:
    """The Monthly activity chart's data for Chart.js, by category.

    Every complete month from the first one with activity, the empty ones
    included. Someone whose first month isn't over sees that month as it is,
    rather than no chart.
    """
    by_period, categories = _pivot_buckets(buckets, value)
    periods = sorted(by_period)
    if span := full_months(periods, fetched, _today()):
        periods = months_between(*span)
    labels = [_format_period(p) for p in periods]

    datasets = []
    for cat in categories:
        color = config.transit_categories.get_color(cat)
        data = [by_period.get(p, {}).get(cat, 0) for p in periods]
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
