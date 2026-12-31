"""The season recap: "Previously on ClipperTV", a year as a story to tap through.

``/recap/2026`` is the page, every card drawn into it as SVG, and
``/recap/2026/<card>.png`` the image a card's Share button sends. Both need
sign-in and only ever show the signed-in rider's own year. Cards with ride
times, money or friends have no image (``analytics.recap.SHAREABLE``).
"""

from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from clippertv.analytics.recap import SHAREABLE, Recap, build_recap, recap_years
from clippertv.analytics.transfers import transfer_savings
from clippertv.data.models import ClipperCard, User
from clippertv.data.queries import QueryLayer, RideFilter
from clippertv.data.user_store import UserStore
from clippertv.derive.modes import LYFT_BIKE
from clippertv.share.draw import to_png
from clippertv.share.recap_cards import draw_card
from clippertv.web.auth import require_auth, visible_cards
from clippertv.web.deps import get_queries, get_user_store
from clippertv.web.routes import period_places, read_now
from clippertv.web.share import last_day_covered
from clippertv.web.templating import make_templates

router = APIRouter()
templates = make_templates()

# What each card is called, for a screen reader.
TITLES = {
    "open": "Opening",
    "rides": "Rides",
    "days": "Days",
    "months": "Month by month",
    "line": "Most ridden",
    "systems": "Transit systems",
    "miles": "Trains and ferries",
    "type": "Your rider sign",
    "bill": "The bill",
    "race": "The race",
    "end": "The whole year",
}


def load_recap(
    year: int,
    user: User,
    cards: list[ClipperCard],
    ql: QueryLayer,
    store: UserStore,
    today: date | None = None,
) -> Recap | None:
    """The rider's year, read from the same remembered queries as the dashboard."""
    accounts = [c.account_number for c in cards]
    fresh, _sharing, people, _known = read_now(user, cards, ql, store)
    ql = ql.snapshot(fresh.rebuilt)
    rows = ql.route_counts(accounts)
    if year not in recap_years(rows):
        return None
    bike_only = all(row[0] == LYFT_BIKE for row in rows)
    counted, latest = accounts, fresh.most_recent_date
    if not bike_only:
        counted = [c.account_number for c in cards if c.kind != "lyft"]
        latest = fresh.newest_transit_ride
    start, end = date(year, 1, 1), date(year + 1, 1, 1)
    # The year before is read too, for the fares transfers are compared with.
    rides = ql.rides(
        counted, RideFilter(start=date(year - 1, 1, 1), end=end), limit=100_000
    )
    return build_recap(
        year,
        name=(user.name or "").strip() or None,
        through=last_day_covered(fresh, latest),
        rows=rows,
        days=ql.rides_by_day(counted),
        rides=rides,
        buckets=ql.monthly_by_category(counted),
        purchases=ql.purchases(counted, start, end),
        savings=transfer_savings(rides, start, end),
        race=period_places(
            user, people, ql, [str(year)], lyft=bike_only, today=today
        ).get(str(year)),
    )


def the_recap(
    year: int,
    user: User = Depends(require_auth),
    cards: list[ClipperCard] = Depends(visible_cards),
    ql: QueryLayer = Depends(get_queries),
    store: UserStore = Depends(get_user_store),
) -> Recap | None:
    return load_recap(year, user, cards, ql, store) if 2000 < year < 2100 else None


@router.get("/recap/{year}", response_class=HTMLResponse)
def recap_page(request: Request, recap: Recap | None = Depends(the_recap)):
    """The story, one card at a time."""
    if recap is None:
        return RedirectResponse("/", status_code=303)
    cards = [
        {
            "id": card,
            "title": TITLES[card],
            "shareable": card in SHAREABLE,
            "art": draw_card(recap, card),
        }
        for card in recap.cards()
    ]
    return templates.TemplateResponse(
        request,
        "recap.html",
        {"year": recap.year, "cards": cards},
        headers={"Cache-Control": "private, no-store"},
    )


@router.get("/recap/{year}/{card}.png")
def recap_image(card: str, recap: Recap | None = Depends(the_recap)):
    """One card as an image to share."""
    if recap is None or card not in SHAREABLE or card not in recap.cards():
        raise HTTPException(404, "No such card")
    return Response(
        to_png(draw_card(recap, card).svg()),
        media_type="image/png",
        headers={"Cache-Control": "private, no-store"},
    )
