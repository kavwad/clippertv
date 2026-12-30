"""Sign-in and sign-out routes for ClipperTV.

Cloudflare Access handles sign-in in front of the app, so these routes only
cover the edges: a page for requests that arrive without an identity, and
sign-out, which ends the Cloudflare Access session.

The home page ``/`` and ``/static/*`` are public paths in Access, so chat apps
can read the link preview tags and image: a signed-out visit to ``/`` gets the
signed-out page (``signed_out_page``), whose "Tap on" goes to ``/login``,
which Access still protects.
"""

from __future__ import annotations

import re

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from clippertv.config import EnvConfig
from clippertv.data.models import User
from clippertv.web.auth import current_user
from clippertv.web.templating import agency_color, make_templates

router = APIRouter()

# What follows /race/ in a race link: a handle, and the code if it has one.
_RACE_LINK = re.compile(r"[a-zA-Z0-9-]+(/[a-z0-9]+)?")
templates = make_templates()

# Cloudflare Access serves this path on every protected hostname.
ACCESS_LOGOUT_PATH = "/cdn-cgi/access/logout"

# Every system the app can show, in the order the signed-out page's carousel
# runs: roughly by yearly ridership (2025 where published, else the latest
# found; CityBus, Petaluma, Dumbarton and Treasure Island are placed by guess).
# A test checks none is missing.
SYSTEMS = (
    "Muni",
    "BART",
    "AC Transit",
    "VTA",
    "Caltrain",
    "SamTrans",
    "Lyft Bike",
    "Marin Transit",
    "SF Bay Ferry",
    "County Connection",
    "Golden Gate Ferry",
    "Golden Gate Transit",
    "Wheels",
    "SMART",
    "Tri Delta Transit",
    "Santa Rosa CityBus",
    "SolTrans",
    "WestCAT",
    "Sonoma County Transit",
    "VINE",
    "Union City Transit",
    "Vacaville City Coach",
    "Petaluma Transit",
    "FAST",
    "Dumbarton Express",
    "Treasure Island Ferry",
)


def signed_out_page(request: Request, status_code: int) -> HTMLResponse:
    """The signed-out page, with a "Tap on" link to the Access-protected URL."""
    return templates.TemplateResponse(
        request,
        "login.html",
        {
            "sign_in_url": f"{EnvConfig.APP_URL.rstrip('/')}/login",
            "systems": [(s, agency_color(s)) for s in SYSTEMS],
        },
        status_code=status_code,
    )


@router.get("/login", response_class=HTMLResponse)
def login_page(
    request: Request,
    user: User | None = Depends(current_user),
    race: str | None = None,
):
    """Point unauthenticated visitors at the public, Access-protected URL.

    Someone who signed in from a friend's race link goes back to it.
    """
    if user is not None:
        ours = race and _RACE_LINK.fullmatch(race)
        target = f"/race/{race}" if ours else "/"
        return RedirectResponse(target, status_code=303)
    return signed_out_page(request, status_code=401)


@router.post("/logout")
def logout():
    """End the Cloudflare Access session (or just go home in local dev)."""
    behind_access = EnvConfig.CF_ACCESS_TEAM_DOMAIN and EnvConfig.CF_ACCESS_AUD
    target = ACCESS_LOGOUT_PATH if behind_access else "/"
    return RedirectResponse(target, status_code=303)
