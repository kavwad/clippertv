"""People a rider may know: their friends' friends, to pick from by name.

Two people race once they've picked each other. Names go both ways: a rider
sees them only after agreeing to show their own (``users.name_shown``), which
the dashboard's banner and the race page each ask once.
"""

from __future__ import annotations

import json
from typing import Literal

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, Response

from clippertv.data.models import User
from clippertv.data.user_store import UserStore
from clippertv.web.auth import require_auth
from clippertv.web.deps import get_user_store
from clippertv.web.templating import make_templates

router = APIRouter(prefix="/people")
templates = make_templates()


def _render(
    request: Request, store: UserStore, user: User, raced: str | None = None
) -> Response:
    """The list as it stands; ``raced`` is someone who just became a friend."""
    context: dict = {"user": user, "people": store.get_people(user)}
    if raced:
        context["raced"] = next(
            (v.other_label for v in store.get_links(user) if v.other_id == raced), None
        )
    return templates.TemplateResponse(request, "partials/people.html", context)


@router.post("/names", response_class=HTMLResponse)
def answer_names(
    request: Request,
    answer: Literal["yes", "no"] = Form(...),
    name: str = Form(""),
    user: User = Depends(require_auth),
    store: UserStore = Depends(get_user_store),
):
    """Show the rider's first name to friends' friends, and theirs to the rider."""
    if name.strip() and not user.name:
        store.set_first_name(user, name)
    store.set_name_shown(user.id, answer == "yes")
    user = store.get_user_by_id(user.id) or user
    response = _render(request, store, user)
    event = {"names-answered": {"shown": answer == "yes"}}
    response.headers["HX-Trigger-After-Settle"] = json.dumps(event)
    return response


@router.post("/{other_id}/pick", response_class=HTMLResponse)
def pick(
    request: Request,
    other_id: str,
    user: User = Depends(require_auth),
    store: UserStore = Depends(get_user_store),
):
    """Pick someone to race. If they had picked the rider, the race starts."""
    raced = store.pick(user, other_id) == "accepted"
    response = _render(request, store, user, raced=other_id if raced else None)
    if raced:
        response.headers["HX-Trigger-After-Settle"] = "friend-added"
    return response


@router.post("/{other_id}/unpick", response_class=HTMLResponse)
def unpick(
    request: Request,
    other_id: str,
    user: User = Depends(require_auth),
    store: UserStore = Depends(get_user_store),
):
    """Take a pick back."""
    store.unpick(user, other_id)
    return _render(request, store, user)
