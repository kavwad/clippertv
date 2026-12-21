"""Sign-in and sign-out routes for ClipperTV.

Cloudflare Access handles sign-in in front of the app, so these routes only
cover the edges: a page for requests that arrive without an identity, and
sign-out, which ends the Cloudflare Access session.

The home page ``/`` and ``/static/*`` are public paths in Access, so chat apps
can read the link preview tags and image: a signed-out visit to ``/`` gets the
signed-out page (``signed_out_page``), whose "Sign in" goes to ``/login``,
which Access still protects.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from clippertv.config import EnvConfig
from clippertv.data.models import User
from clippertv.web.auth import current_user
from clippertv.web.templating import agency_color, make_templates

router = APIRouter()
templates = make_templates()

# Cloudflare Access serves this path on every protected hostname.
ACCESS_LOGOUT_PATH = "/cdn-cgi/access/logout"

# Every system the app can show, in the order the signed-out page's carousel
# runs: the big ones first, then the rest. A test checks none is missing.
SYSTEMS = (
    "BART",
    "Muni",
    "Caltrain",
    "AC Transit",
    "SF Bay Ferry",
    "Golden Gate Transit",
    "VTA",
    "SMART",
    "SamTrans",
    "Golden Gate Ferry",
    "Lyft Bike",
    "Marin Transit",
    "Santa Rosa CityBus",
    "County Connection",
    "Tri Delta Transit",
    "Wheels",
    "WestCAT",
    "Petaluma Transit",
    "SolTrans",
    "FAST",
    "Sonoma County Transit",
    "VINE",
    "Union City Transit",
    "Vacaville City Coach",
    "Treasure Island Ferry",
    "Dumbarton Express",
)
# The charts file all three under "Ferry", so they have no color of their own.
_FERRY_COLORS = {
    "SF Bay Ferry": "#67C7C2",
    "Golden Gate Ferry": "#B5473A",
    "Treasure Island Ferry": "#7A8FA6",
}


def signed_out_page(request: Request, status_code: int) -> HTMLResponse:
    """The signed-out page, with a "Sign in" link to the Access-protected URL."""
    return templates.TemplateResponse(
        request,
        "login.html",
        {
            "sign_in_url": f"{EnvConfig.APP_URL.rstrip('/')}/login",
            "systems": [(s, _FERRY_COLORS.get(s) or agency_color(s)) for s in SYSTEMS],
        },
        status_code=status_code,
    )


@router.get("/login", response_class=HTMLResponse)
def login_page(request: Request, user: User | None = Depends(current_user)):
    """Point unauthenticated visitors at the public, Access-protected URL."""
    if user is not None:
        return RedirectResponse("/", status_code=303)
    return signed_out_page(request, status_code=401)


@router.post("/logout")
def logout():
    """End the Cloudflare Access session (or just go home in local dev)."""
    behind_access = EnvConfig.CF_ACCESS_TEAM_DOMAIN and EnvConfig.CF_ACCESS_AUD
    target = ACCESS_LOGOUT_PATH if behind_access else "/"
    return RedirectResponse(target, status_code=303)
