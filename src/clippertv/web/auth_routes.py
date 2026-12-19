"""Sign-in and sign-out routes for ClipperTV.

Cloudflare Access handles sign-in in front of the app, so these routes only
cover the edges: a page for requests that arrive without an identity, and
sign-out, which ends the Cloudflare Access session.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from clippertv.config import EnvConfig
from clippertv.data.models import User
from clippertv.web.auth import current_user
from clippertv.web.templating import make_templates

router = APIRouter()
templates = make_templates()

# Cloudflare Access serves this path on every protected hostname.
ACCESS_LOGOUT_PATH = "/cdn-cgi/access/logout"


@router.get("/login", response_class=HTMLResponse)
def login_page(request: Request, user: User | None = Depends(current_user)):
    """Point unauthenticated visitors at the public, Access-protected URL."""
    if user is not None:
        return RedirectResponse("/", status_code=303)
    return templates.TemplateResponse(
        request, "login.html", {"app_url": EnvConfig.APP_URL}, status_code=401
    )


@router.post("/logout")
def logout():
    """End the Cloudflare Access session (or just go home in local dev)."""
    behind_access = EnvConfig.CF_ACCESS_TEAM_DOMAIN and EnvConfig.CF_ACCESS_AUD
    target = ACCESS_LOGOUT_PATH if behind_access else "/"
    return RedirectResponse(target, status_code=303)
