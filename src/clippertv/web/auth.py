"""Who is signed in, as FastAPI dependencies.

Sign-in is handled by Cloudflare Access in front of the app; see cf_access.py.
The user is resolved by the ``current_user`` dependency, so only routes that
ask for it pay for the token check and the user lookup: static files and the
CSRF check never touch the database.
"""

from __future__ import annotations

import contextlib

from fastapi import Depends, Request
from fastapi.responses import RedirectResponse, Response
from starlette.requests import HTTPConnection

from clippertv import logs
from clippertv.config import EnvConfig
from clippertv.data.models import ClipperCard, User
from clippertv.data.user_store import UserStore
from clippertv.web.cf_access import COOKIE_NAME as ACCESS_COOKIE
from clippertv.web.cf_access import HEADER_NAME as ACCESS_HEADER
from clippertv.web.cf_access import AccessVerifier
from clippertv.web.deps import get_user_store


class AccessIdentity:
    """Turn a request's Cloudflare Access token into the signed-in email.

    Sign-in itself happens at Cloudflare, so a first visit by a new email
    creates that user (they connect Clipper afterwards in Settings).
    """

    def __init__(self, verifier: AccessVerifier | None = None) -> None:
        self._verifier = verifier

    def _get_verifier(self) -> AccessVerifier | None:
        if self._verifier is None:
            team = EnvConfig.CF_ACCESS_TEAM_DOMAIN
            aud = EnvConfig.CF_ACCESS_AUD
            if team and aud:
                self._verifier = AccessVerifier(team, aud)
        return self._verifier

    def prepare(self) -> None:
        """Do the first token check's setup ahead of time; it can fail safely."""
        verifier = self._get_verifier()
        if verifier is not None:
            with contextlib.suppress(Exception):
                verifier.prepare()

    def email_for(self, request: HTTPConnection) -> str | None:
        verifier = self._get_verifier()
        if verifier is None:
            if EnvConfig.CF_ACCESS_TEAM_DOMAIN or EnvConfig.CF_ACCESS_AUD:
                # Half-configured Access: fail closed rather than fall back.
                logs.annotate(auth={"misconfigured": True})
                logs.error(
                    "auth.misconfigured",
                    message="Set both CF_ACCESS_TEAM_DOMAIN and CF_ACCESS_AUD",
                )
                return None
            # Not behind Cloudflare Access: only local dev may stand in an email.
            dev_email = EnvConfig.DEV_AUTH_EMAIL
            return dev_email.strip().lower() if dev_email else None

        token = request.headers.get(ACCESS_HEADER) or request.cookies.get(ACCESS_COOKIE)
        if not token:
            return None
        # The first call fetches Cloudflare's signing keys over the network;
        # sync dependencies run in the thread pool, so that doesn't block.
        return verifier.email_from_token(token)


_identity = AccessIdentity()


def get_identity() -> AccessIdentity:
    return _identity


def _user_store(request: Request) -> UserStore:
    """``get_user_store``, honouring test overrides, built only when needed.

    Not a ``Depends`` parameter: FastAPI would build it before the token is
    checked, so a signed-out request would need a working database.
    """
    factory = request.app.dependency_overrides.get(get_user_store, get_user_store)
    return factory()


def current_user(
    request: Request,
    identity: AccessIdentity = Depends(get_identity),
) -> User | None:
    """The signed-in user, or None. Also kept on ``request.state`` for templates.

    Their cards come in the same round trip to the database, for ``all_cards``.
    """
    email = identity.email_for(request)
    user, cards = _user_store(request).get_rider(email) if email else (None, [])
    request.state.user = user
    request.state.cards = cards
    if user is not None:
        logs.annotate(user_id=user.id)
    return user


def require_auth(request: Request, user: User | None = Depends(current_user)) -> User:
    """The signed-in user; anyone else is sent to /login."""
    if user is not None:
        return user
    if request.headers.get("HX-Request"):
        raise _htmx_login_redirect()
    raise _html_login_redirect()


def all_cards(
    request: Request, _user: User = Depends(require_auth)
) -> list[ClipperCard]:
    """The signed-in user's cards, hidden ones included, oldest first.

    As they were when the request came in: a route that changes cards reads
    them again.
    """
    return request.state.cards


def visible_cards(cards: list[ClipperCard] = Depends(all_cards)) -> list[ClipperCard]:
    """The cards the dashboard shows (not hidden)."""
    return [c for c in cards if not c.hidden]


class _htmx_login_redirect(Exception):
    """Signal for HTMX auth failure."""


class _html_login_redirect(Exception):
    """Signal for regular auth failure."""


def auth_exception_handlers() -> dict:
    """Return exception handlers to register on the FastAPI app."""

    async def htmx_redirect(_request: Request, _exc: _htmx_login_redirect):
        return Response(status_code=401, headers={"HX-Redirect": "/login"})

    async def html_redirect(request: Request, _exc: _html_login_redirect):
        if request.url.path == "/":
            # Public at Cloudflare, so link previews unfurl: answer with the
            # signed-out page and its preview tags instead of a redirect.
            from clippertv.web.auth_routes import signed_out_page

            return signed_out_page(request, status_code=200)
        return RedirectResponse("/login", status_code=303)

    return {
        _htmx_login_redirect: htmx_redirect,
        _html_login_redirect: html_redirect,
    }
