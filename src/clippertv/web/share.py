"""Images riders can share: the dialog's choices, and each image as a PNG.

``/partials/share`` lists what the rider can share, for the dialog on the
dashboard; ``/share.png?key=...`` draws one of them. Both need sign-in, and an
image only ever shows the signed-in rider's own numbers.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date, datetime

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, Response

from clippertv.analytics.standings import Standing
from clippertv.analytics.summary import covered_through
from clippertv.config import LOCAL_TZ
from clippertv.data.models import ClipperCard, User
from clippertv.data.queries import Freshness, QueryLayer
from clippertv.data.user_store import UserStore
from clippertv.derive.modes import LYFT_BIKE
from clippertv.share.build import ShareData
from clippertv.share.draw import to_png
from clippertv.web.auth import require_auth, visible_cards
from clippertv.web.deps import get_queries, get_user_store
from clippertv.web.routes import period_places
from clippertv.web.templating import local_date, make_templates

router = APIRouter()
templates = make_templates()


def last_day_covered(fresh: Freshness, latest: str | None) -> date:
    """The last day a rider's data covers; ``latest`` is their newest ride's."""
    newest = date.fromisoformat(latest) if latest else None
    if fresh.as_of:
        return covered_through(local_date(fresh.as_of), newest)
    return newest or datetime.now(LOCAL_TZ).date()


def share_data(
    user: User = Depends(require_auth),
    cards: list[ClipperCard] = Depends(visible_cards),
    ql: QueryLayer = Depends(get_queries),
    store: UserStore = Depends(get_user_store),
) -> ShareData:
    """The signed-in rider's rides, for drawing."""
    accounts = [c.account_number for c in cards]
    fresh = ql.freshness(accounts)
    ql = ql.snapshot(fresh.rebuilt)
    rows = ql.route_counts(accounts)
    latest = fresh.most_recent_date
    counted = accounts
    if any(row[0] != LYFT_BIKE for row in rows):
        # Totals and streaks are transit, as on the dashboard.
        latest = fresh.newest_transit_ride
        counted = [c.account_number for c in cards if c.kind != "lyft"]
    today = last_day_covered(fresh, latest)

    def rides_between(start: date, end: date) -> int:
        return ql.totals_by_group([(counted, start, end)])[0][0]

    def places(months: Iterable[str]) -> dict[str, Standing]:
        people = store.get_comparison_cards(user, cards)
        lyft = all(row[0] == LYFT_BIKE for row in rows)
        return period_places(user, people, ql, months, lyft=lyft)

    return ShareData(
        rows,
        ql.ride_days(counted),
        # Only a name they chose: the dashboard falls back to the start of
        # their email address, which doesn't belong on a public image.
        name=(user.name or "").strip() or None,
        today=today,
        rides_between=rides_between,
        whole=all(
            c.uploaded_at is not None and local_date(c.uploaded_at) >= today
            for c in cards
            if c.kind == "bank"
        ),
        places=places,
    )


@router.get("/partials/share", response_class=HTMLResponse)
def share_dialog(
    request: Request,
    key: str | None = Query(None, max_length=120),
    data: ShareData = Depends(share_data),
):
    """What the rider can share, for the dashboard's share dialog. ``key`` is the
    image it opens at, offered even when it's a line that wouldn't make the list."""
    return templates.TemplateResponse(
        request,
        "partials/share.html",
        {"groups": data.groups(key), "named": data.name is not None},
    )


@router.get("/share.png")
def share_image(
    key: str = Query(max_length=120), data: ShareData = Depends(share_data)
):
    """One of the rider's images, drawn from their rides as they stand now."""
    svg = data.svg(key)
    if svg is None:
        raise HTTPException(404, "No such image")
    return Response(
        to_png(svg),
        media_type="image/png",
        headers={"Cache-Control": "private, no-store"},
    )
