"""Personal race links: ``/race/<handle>``.

Every rider has one, named for their first name (``UserStore.claim_handle``),
and can change it in Settings and share it with anyone. Handles
can be guessed, so opening one shares nothing: it lets a friend ask to race,
and the rider accepts (on the dashboard's notice or in Settings).

The page is meant to be a public path in Cloudflare Access, like ``/``, so chat
apps can unfurl the link and a new rider sees who it's from before signing up.
Signed out, its buttons go to ``/login?race=<handle>``, which Access protects;
Access keeps the query string through sign-in, and ``/login`` then returns the
rider here.
"""

from __future__ import annotations

from urllib.parse import quote, urlencode

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from clippertv.config import EnvConfig
from clippertv.data.models import User
from clippertv.data.user_store import UserStore
from clippertv.web.auth import current_user
from clippertv.web.deps import get_user_store
from clippertv.web.templating import make_templates

router = APIRouter()
templates = make_templates()


def race_url(handle: str) -> str:
    """The public address of a rider's race link."""
    return f"{EnvConfig.APP_URL.rstrip('/')}/race/{handle}"


def _sign_in_url(handle: str) -> str:
    query = urlencode({"race": handle})
    return f"{EnvConfig.APP_URL.rstrip('/')}/login?{query}"


@router.get("/race/{handle}", response_class=HTMLResponse)
def race_page(
    request: Request,
    handle: str,
    user: User | None = Depends(current_user),
    store: UserStore = Depends(get_user_store),
) -> Response:
    """Whose link it is, and a button to race them (or sign up first)."""
    owner = store.get_user_by_handle(handle)
    context: dict = {"state": "gone", "has_cards": bool(request.state.cards)}
    if owner is not None and owner.handle is not None:
        context = {
            **context,
            "state": store.race_state(user, owner) if user else "open",
            "name": owner.race_label,
            "handle": owner.handle,
            "race_url": race_url(owner.handle),
            "sign_in_url": _sign_in_url(owner.handle),
        }
    return templates.TemplateResponse(
        request,
        "race.html",
        context,
        status_code=404 if owner is None else 200,
        headers={"Cache-Control": "no-store"},
    )


@router.post("/race/{handle}")
def ask_to_race(
    handle: str,
    user: User | None = Depends(current_user),
    store: UserStore = Depends(get_user_store),
    name: str = Form(""),
) -> Response:
    """Ask the link's owner to race, then show the page with the outcome.

    A new rider gives their first name in the same form.
    """
    if user is None:
        return RedirectResponse(_sign_in_url(handle), status_code=303)
    owner = store.get_user_by_handle(handle)
    if owner is not None:
        if name.strip() and not user.name:
            store.set_first_name(user, name)
        store.invite_to_compare(user, owner.email, via_handle=owner.handle)
    return RedirectResponse(f"/race/{quote(handle, safe='')}", status_code=303)
