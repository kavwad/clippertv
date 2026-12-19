"""Reject cross-site requests that change state (CSRF protection).

Sign-in rides on Cloudflare Access's ``CF_Authorization`` cookie, which a
browser may attach to a form another site posts to us. So every request that
can change something (anything but GET, HEAD, OPTIONS) must come from our own
pages. Browsers say where a request came from in ``Sec-Fetch-Site`` (all
current ones) or, failing that, ``Origin``; a request with neither is not from
a browser page and so can't be a forged one.
"""

from __future__ import annotations

from urllib.parse import urlsplit

from starlette.datastructures import Headers
from starlette.responses import PlainTextResponse
from starlette.types import ASGIApp, Receive, Scope, Send

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
# "none" means the user started the request themselves (address bar, bookmark).
ALLOWED_FETCH_SITES = frozenset({"same-origin", "none"})


def _origin(url: str) -> str | None:
    """``scheme://host[:port]`` of a URL, lowercased, or None if it has none."""
    parts = urlsplit(url.strip())
    if not parts.scheme or not parts.netloc:
        return None
    return f"{parts.scheme}://{parts.netloc}".lower()


class SameOriginMiddleware:
    """Return 403 for state-changing requests that come from another site.

    ``trusted_origins`` are the public URLs the app is served at (APP_URL). The
    request's own host counts too, for local dev. Behind the Cloudflare Worker
    the Host header is the Modal origin, not the public hostname, so the public
    one has to be listed.
    """

    def __init__(
        self, app: ASGIApp, /, trusted_origins: list[str] | None = None
    ) -> None:
        self.app = app
        self.trusted = {o for o in map(_origin, trusted_origins or []) if o}

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] in SAFE_METHODS:
            await self.app(scope, receive, send)
            return

        headers = Headers(scope=scope)
        if self._allowed(headers, scope):
            await self.app(scope, receive, send)
            return

        response = PlainTextResponse("Cross-site request refused", status_code=403)
        await response(scope, receive, send)

    def _allowed(self, headers: Headers, scope: Scope) -> bool:
        fetch_site = headers.get("sec-fetch-site")
        if fetch_site is not None:
            return fetch_site.lower() in ALLOWED_FETCH_SITES

        origin = headers.get("origin")
        if origin is None:
            # Not sent by a browser page (curl, scripts, tests): not CSRF.
            return True
        own = _origin(f"{scope.get('scheme', 'http')}://{headers.get('host', '')}")
        return _origin(origin) in self.trusted | {own}
