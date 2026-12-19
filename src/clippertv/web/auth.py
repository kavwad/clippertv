"""Authentication backend and dependencies for ClipperTV web app.

Sign-in is handled by Cloudflare Access in front of the app; see cf_access.py.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

from fastapi import Request
from fastapi.responses import RedirectResponse, Response
from starlette.authentication import (
    AuthCredentials,
    AuthenticationBackend,
    BaseUser,
)

from clippertv.config import EnvConfig
from clippertv.data.user_store import UserStore
from clippertv.web.cf_access import COOKIE_NAME as ACCESS_COOKIE
from clippertv.web.cf_access import HEADER_NAME as ACCESS_HEADER
from clippertv.web.cf_access import AccessVerifier

if TYPE_CHECKING:
    from starlette.requests import HTTPConnection

    from clippertv.data.models import User

log = logging.getLogger(__name__)

_user_store: UserStore | None = None


def get_user_store() -> UserStore:
    global _user_store
    if _user_store is None:
        _user_store = UserStore.from_env()
    return _user_store


class AuthenticatedUser(BaseUser):
    """Wraps a clippertv User model for Starlette's auth system."""

    def __init__(self, user: User) -> None:
        self.user = user

    @property
    def is_authenticated(self) -> bool:
        return True

    @property
    def display_name(self) -> str:
        return self.user.name or self.user.email

    @property
    def identity(self) -> str:
        return self.user.id

    @property
    def needs_reauth(self) -> bool:
        return self.user.needs_reauth


class AccessAuthBackend(AuthenticationBackend):
    """Resolve the Cloudflare Access identity on each request to a User.

    Sign-in itself happens at Cloudflare, so a first visit by a new email
    creates that user here (they connect Clipper afterwards in Settings).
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

    async def _email_for(self, conn: HTTPConnection) -> str | None:
        verifier = self._get_verifier()
        if verifier is None:
            if EnvConfig.CF_ACCESS_TEAM_DOMAIN or EnvConfig.CF_ACCESS_AUD:
                # Half-configured Access: fail closed rather than fall back.
                log.error("Set both CF_ACCESS_TEAM_DOMAIN and CF_ACCESS_AUD")
                return None
            # Not behind Cloudflare Access: only local dev may stand in an email.
            dev_email = EnvConfig.DEV_AUTH_EMAIL
            return dev_email.strip().lower() if dev_email else None

        token = conn.headers.get(ACCESS_HEADER) or conn.cookies.get(ACCESS_COOKIE)
        if not token:
            return None
        # The first call fetches Cloudflare's signing keys over the network.
        return await asyncio.to_thread(verifier.email_from_token, token)

    async def authenticate(
        self, conn: HTTPConnection
    ) -> tuple[AuthCredentials, BaseUser] | None:
        email = await self._email_for(conn)
        if not email:
            return None

        user = get_user_store().get_or_create_user_by_email(email)
        return AuthCredentials(["authenticated"]), AuthenticatedUser(user)


def require_auth(request: Request) -> User:
    """FastAPI dependency — returns User or redirects to /login."""
    if request.user.is_authenticated:
        return request.user.user

    if request.headers.get("HX-Request"):
        raise _htmx_login_redirect()

    raise _html_login_redirect()


class _htmx_login_redirect(Exception):
    """Signal for HTMX auth failure."""


class _html_login_redirect(Exception):
    """Signal for regular auth failure."""


def auth_exception_handlers() -> dict:
    """Return exception handlers to register on the FastAPI app."""

    async def htmx_redirect(_request: Request, _exc: _htmx_login_redirect):
        return Response(status_code=401, headers={"HX-Redirect": "/login"})

    async def html_redirect(_request: Request, _exc: _html_login_redirect):
        return RedirectResponse("/login", status_code=303)

    return {
        _htmx_login_redirect: htmx_redirect,
        _html_login_redirect: html_redirect,
    }
