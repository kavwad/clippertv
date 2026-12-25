"""The first-name question a new rider answers once, right after signing up.

The name is what friends see, and the start of the rider's race link
(``race_routes.py``): "Sam" gets ``/race/sam``, or ``/race/sam2`` if that's
taken. ``/login`` and the dashboard send riders here; someone who came from a
friend's race link (``?race=<handle>``) goes back to it afterwards.
"""

from __future__ import annotations

from urllib.parse import quote, urlencode

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from clippertv.data.models import User
from clippertv.data.user_store import UserStore
from clippertv.web.auth import require_auth
from clippertv.web.deps import get_user_store
from clippertv.web.race_routes import race_url
from clippertv.web.templating import make_templates

router = APIRouter()
templates = make_templates()


def next_page(user: User, race: str | None) -> str:
    """Where to go after signing in: the name question, a race link, or home."""
    if not user.name:
        return "/welcome?" + urlencode({"race": race}) if race else "/welcome"
    return _race_path(race) or "/"


def _race_path(race: str | None) -> str | None:
    return f"/race/{quote(race, safe='')}" if race else None


@router.get("/welcome", response_class=HTMLResponse)
def welcome_page(
    request: Request,
    user: User = Depends(require_auth),
    race: str | None = None,
) -> Response:
    if user.name:
        return RedirectResponse(next_page(user, race), status_code=303)
    return templates.TemplateResponse(
        request,
        "welcome.html",
        {
            "race": race,
            "has_link": bool(user.handle),
            "example": race_url("sam").split("://")[-1],
            # Not "/", which would ask again.
            "skip_url": _race_path(race) or "/settings",
        },
    )


@router.post("/welcome")
def save_first_name(
    user: User = Depends(require_auth),
    store: UserStore = Depends(get_user_store),
    name: str = Form(""),
    race: str | None = Form(None),
) -> Response:
    """Save the name and, for a rider without a race link, make one from it."""
    name = name.strip()[:50]
    if name:
        store.update_user_name(user.id, name)
        if not user.handle:
            store.claim_handle(user.id, name)
        user = user.model_copy(update={"name": name})
    return RedirectResponse(next_page(user, race), status_code=303)
