"""Static files with browser caching.

Pages link static files with a ``?v=`` fingerprint of the static folder (see
``templating.static_url``), so a fingerprinted URL never changes content and
browsers may keep it for a year without asking again. Files linked without
one (the fonts, which style.css names directly) are kept for a day and then
revalidated against their ETag.
"""

from __future__ import annotations

from starlette.staticfiles import StaticFiles
from starlette.types import Message, Receive, Scope, Send

FINGERPRINTED = "public, max-age=31536000, immutable"
UNVERSIONED = "public, max-age=86400"


class CachedStaticFiles(StaticFiles):
    """``StaticFiles`` that sets Cache-Control on what it serves."""

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        versioned = b"v=" in scope.get("query_string", b"")
        policy = (FINGERPRINTED if versioned else UNVERSIONED).encode()

        async def send_with_cache(message: Message) -> None:
            if message["type"] == "http.response.start":
                status = message.get("status", 200)
                if status in (200, 304):
                    headers = list(message.get("headers", []))
                    headers.append((b"cache-control", policy))
                    message = {**message, "headers": headers}
            await send(message)

        await super().__call__(scope, receive, send_with_cache)
