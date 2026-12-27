"""``/email/<token>``: where the link at the bottom of every email goes.

A public path in Cloudflare Access: unsubscribing must work without signing in,
and Gmail's own unsubscribe button posts here itself. The token is the
credential, and it can do nothing but turn a rider's emails on and off, so the
page says nothing about whose they are. Opening the link changes nothing, since
mail scanners open every link; it takes the button.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Form, Query, Request
from fastapi.responses import HTMLResponse, Response

from clippertv.data.db import Database
from clippertv.mail.store import (
    SWITCHES,
    MailSettings,
    set_switch,
    settings_by_token,
)
from clippertv.web.deps import get_db
from clippertv.web.templating import make_templates

router = APIRouter(prefix="/email")
templates = make_templates()


def _page(
    request: Request, found: MailSettings | None, kind: str, *, done: bool = False
) -> HTMLResponse:
    context: dict = {"found": found is not None}
    if found:
        context |= {
            "switches": SWITCHES,
            "emails_off": found.off,
            "emails_url": f"/email/{found.token}",
            "kind": kind if kind in SWITCHES else None,
            "done": done,
        }
    return templates.TemplateResponse(
        request,
        "emails.html",
        context,
        status_code=200 if found else 404,
        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
    )


@router.get("/{token}", response_class=HTMLResponse)
def emails_page(
    request: Request,
    token: str,
    kind: str = Query("", max_length=20),
    db: Database = Depends(get_db),
) -> Response:
    """The switches, and a button for the kind of email they came from."""
    return _page(request, settings_by_token(db, token), kind)


@router.post("/{token}/unsubscribe", response_class=HTMLResponse)
def unsubscribe(
    request: Request,
    token: str,
    kind: str = Query("", max_length=20),
    db: Database = Depends(get_db),
) -> Response:
    """Turn one kind of email off, or all of them if it isn't a known one."""
    found = settings_by_token(db, token)
    if found:
        for switch in [kind] if kind in SWITCHES else SWITCHES:
            set_switch(db, found.user_id, switch, False)
        found = settings_by_token(db, token)
    return _page(request, found, kind, done=True)


@router.post("/{token}")
def set_email(
    token: str,
    kind: str = Form(..., max_length=20),
    on: bool = Form(False),
    db: Database = Depends(get_db),
) -> Response:
    """Turn one kind of email on or off."""
    found = settings_by_token(db, token)
    if not found or kind not in SWITCHES:
        return Response("No such email", status_code=404)
    set_switch(db, found.user_id, kind, on)
    return Response(status_code=204)
