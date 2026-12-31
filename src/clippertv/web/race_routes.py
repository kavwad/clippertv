"""Personal race links: ``/race/<handle>``.

Every rider has one, named for their first name (``UserStore.claim_handle``),
and can change it in Settings and share it with anyone. The link they share
ends in a code nobody can guess (``/race/<handle>/<code>``): whoever opens it
was sent it, so racing starts with their tap and the owner is told. Handles
alone can be guessed, so ``/race/<handle>`` (every link sent before the codes)
shares nothing: it lets a friend ask to race, and the rider accepts (on the
dashboard's notice or in Settings).

The page is meant to be a public path in Cloudflare Access, like ``/``, so chat
apps can unfurl the link and a new rider sees who it's from before signing up.
Signed out, its buttons go to ``/login?race=<handle>``, which Access protects;
Access keeps the query string through sign-in, and ``/login`` then returns the
rider here.
"""

from __future__ import annotations

import secrets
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


def race_url(handle: str, code: str | None = None) -> str:
    """The public address of a rider's race link, with its code if given."""
    return f"{EnvConfig.APP_URL.rstrip('/')}/race/{_path(handle, code)}"


def own_race_url(user: User) -> str | None:
    """The link a rider shares; None while it's off."""
    return race_url(user.handle, user.race_code) if user.handle else None


def _path(handle: str, code: str | None) -> str:
    return f"{handle}/{code}" if code else handle


def _sign_in_url(handle: str, code: str | None) -> str:
    query = urlencode({"race": _path(handle, code)}, safe="/")
    return f"{EnvConfig.APP_URL.rstrip('/')}/login?{query}"


def _sent(owner: User | None, code: str | None) -> bool:
    """Whether this is the link its owner shares, not a guessed name."""
    return bool(
        owner
        and owner.race_code
        and code
        and secrets.compare_digest(owner.race_code.encode(), code.encode())
    )


@router.get("/race/{handle}", response_class=HTMLResponse)
@router.get("/race/{handle}/{code}", response_class=HTMLResponse)
def race_page(
    request: Request,
    handle: str,
    code: str | None = None,
    user: User | None = Depends(current_user),
    store: UserStore = Depends(get_user_store),
) -> Response:
    """Whose link it is, and a button to race them (or sign up first)."""
    owner = store.get_user_by_handle(handle)
    context: dict = {"state": "gone", "has_cards": bool(request.state.cards)}
    if owner is not None and owner.handle is not None:
        sent = _sent(owner, code)
        code = code if sent else None  # an old or wrong one is no use
        state = store.race_state(user, owner) if user else "open"
        if sent and state == "asked":
            state = "open"  # no need to wait any more
        context = {
            **context,
            "state": state,
            "sent": sent,
            "name": owner.race_label,
            "handle": owner.handle,
            "path": _path(owner.handle, code),
            # Never the code to someone who came without it.
            "race_url": own_race_url(owner)
            if state == "own"
            else race_url(owner.handle, code),
            "sign_in_url": _sign_in_url(owner.handle, code),
        }
        if user and state == "linked":
            context |= {"user": user, "people": store.get_people(user)}
    return templates.TemplateResponse(
        request,
        "race.html",
        context,
        status_code=404 if owner is None else 200,
        headers={"Cache-Control": "no-store"},
    )


@router.post("/race/{handle}")
@router.post("/race/{handle}/{code}")
def ask_to_race(
    handle: str,
    code: str | None = None,
    user: User | None = Depends(current_user),
    store: UserStore = Depends(get_user_store),
    name: str = Form(""),
) -> Response:
    """Race the link's owner, or ask to, then show the page with the outcome.

    A new rider gives their first name in the same form.
    """
    if user is None:
        return RedirectResponse(_sign_in_url(handle, code), status_code=303)
    owner = store.get_user_by_handle(handle)
    if owner is not None:
        if name.strip() and not user.name:
            store.set_first_name(user, name)
        if _sent(owner, code):
            store.join_race(user, owner)
        else:
            store.invite_to_compare(user, owner.email, via_handle=owner.handle)
    path = quote(_path(handle, code))
    return RedirectResponse(f"/race/{path}", status_code=303)
