"""Friend invite links: ``/invite/<token>``.

The page is meant to be a public path in Cloudflare Access, like ``/``, so chat
apps can unfurl the link and a new rider sees who invited them before signing
in. Signed out, its "Tap on" goes to ``/login?invite=<token>``, which Access
protects; Access keeps the query string through sign-in, and ``/login`` then
returns the rider here to accept. Nothing is linked, and the link isn't used
up, until they press Accept.
"""

from __future__ import annotations

from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from clippertv.config import EnvConfig
from clippertv.data.models import User
from clippertv.data.user_store import UserStore
from clippertv.web.auth import current_user
from clippertv.web.deps import get_user_store
from clippertv.web.templating import make_templates

router = APIRouter()
templates = make_templates()


def invite_url(token: str) -> str:
    """The public address of an invite link."""
    return f"{EnvConfig.APP_URL.rstrip('/')}/invite/{token}"


def _sign_in_url(token: str) -> str:
    query = urlencode({"invite": token})
    return f"{EnvConfig.APP_URL.rstrip('/')}/login?{query}"


@router.get("/invite/{token}", response_class=HTMLResponse)
def invite_page(
    request: Request,
    token: str,
    user: User | None = Depends(current_user),
    store: UserStore = Depends(get_user_store),
) -> Response:
    """Who the invite is from, and Accept (or sign in first)."""
    invite = store.open_invite_link(token, user)
    context: dict = {"state": invite.state, "inviter": invite.inviter_label}
    if invite.state != "gone":
        context |= {"token": token, "invite_url": invite_url(token)}
    if user is None:
        context["sign_in_url"] = _sign_in_url(token)
    elif invite.state == "linked":
        context["has_cards"] = bool(store.get_user_clipper_cards(user.id))
    return templates.TemplateResponse(
        request,
        "invite.html",
        context,
        status_code=404 if invite.state == "gone" else 200,
        # The address is the invite: don't cache it or pass it to other sites.
        headers={"Cache-Control": "no-store", "Referrer-Policy": "same-origin"},
    )


@router.post("/invite/{token}/accept")
def accept_invite_link(
    token: str,
    user: User | None = Depends(current_user),
    store: UserStore = Depends(get_user_store),
) -> Response:
    """Link the two riders, then show the page again with the outcome."""
    if user is None:
        return RedirectResponse(_sign_in_url(token), status_code=303)
    store.accept_invite_link(user, token)
    return RedirectResponse(f"/invite/{token}", status_code=303)
