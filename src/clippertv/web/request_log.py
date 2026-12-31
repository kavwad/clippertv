"""One wide event per web request (``event=request``).

Outermost middleware: it opens the event before anything else runs and emits
it once the response has gone out (or the app has raised). Routes and
dependencies add to it with ``logs.annotate`` / ``logs.incr``: the signed-in
user (``web/auth.py``), database round trips (``data/db.py``), what a page
rendered. Query values stay out (ride filters name places a rider goes); only
the parameter names are kept.
"""

from __future__ import annotations

import re

from starlette.datastructures import Headers
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from clippertv import logs

# A race link names a rider (logs know riders only by user id), and its code
# starts a race. The token in an email's unsubscribe link is a secret.
_PRIVATE = re.compile(r"^/(race|email)/.+")


class RequestLogMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = Headers(scope=scope)
        query = scope.get("query_string", b"").decode("latin-1")
        fields = {
            # Cloudflare's ray id ties this line to the Worker's and Access's.
            "request_id": headers.get("cf-ray") or logs.new_request_id(),
            "method": scope["method"],
            "path": _PRIVATE.sub(r"/\1/<handle>", scope["path"]),
            "query_keys": sorted({p.split("=", 1)[0] for p in query.split("&") if p}),
            "htmx": headers.get("hx-request") == "true",
            "country": headers.get("cf-ipcountry"),
            "user_agent": (headers.get("user-agent") or "")[:200],
        }
        with logs.event(
            "request", **{k: v for k, v in fields.items() if v not in (None, "")}
        ) as ev:

            async def send_and_record(message: Message) -> None:
                if message["type"] == "http.response.start":
                    ev["status"] = message["status"]
                    if message["status"] >= 500:
                        ev["outcome"] = "error"
                await send(message)

            try:
                await self.app(scope, receive, send_and_record)
            finally:
                route = scope.get("route")
                if route is not None and hasattr(route, "path"):
                    # The route's pattern, so /api/x/{id} groups as one.
                    ev["route"] = route.path
                ev.setdefault("status", 500)
