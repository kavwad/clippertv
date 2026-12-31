"""Page the on-call Claude when production needs a look.

The on-call is a Claude Code scheduled task in this project with an API
trigger: a POST to ``ONCALL_URL`` with ``ONCALL_TOKEN`` starts a new thread
that reads the alert (the failing event, as JSON), finds the cause and opens a
fix PR. Both come from the ``clippertv`` Modal secret; unset, nothing pages.

What pages (``logs.py`` decides): a top-level event that ended in error (a
request that answered 5xx, the ingest cron, a rebuild or first import on its
own), or one during which ``logs.error`` was called (a job that wouldn't
start). Events inside another (one account's fetch inside a run) page only
through the one around them, so one incident is one page. Only production
pages; the preview, CI and local runs never do.

Each page starts a session on Kaveh's plan, the trigger takes at most 30 fires
an hour and a retried POST is a second session, so the same error pages at
most once an hour per container, and a failed POST is not retried.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from typing import Any

import requests

# Logged through the stdlib logger, never logs.error: a failed page must not
# page again.
_log = logging.getLogger("clippertv.paging")

COOLDOWN_SECONDS = 3600
MAX_TEXT = 60_000
API_VERSION = "2026-10-21"

_last_paged: dict[tuple[str, ...], float] = {}
_lock = threading.Lock()


def enabled() -> bool:
    """Whether errors page: only in production, with the on-call set up."""
    production = (
        os.getenv("MODAL_IS_REMOTE") == "1" and os.getenv("CLIPPERTV_PREVIEW") != "1"
    )
    return production and bool(os.getenv("ONCALL_URL") and os.getenv("ONCALL_TOKEN"))


def fingerprint(line: dict[str, Any]) -> tuple[str, ...]:
    """What makes two alerts the same incident."""
    error = line.get("error") or {}
    return (
        str(line.get("event", "")),
        str(line.get("route", "")),
        str(error.get("type") or error.get("message", ""))[:80],
        ",".join(map(str, line.get("alerts", []))),
    )


def page(line: dict[str, Any], *, now: float | None = None) -> bool:
    """Send one alert to the on-call; False if not sent (off, cooling down)."""
    if not enabled():
        return False
    now = time.monotonic() if now is None else now
    key = fingerprint(line)
    with _lock:
        last = _last_paged.get(key)
        if last is not None and now - last < COOLDOWN_SECONDS:
            return False
        _last_paged[key] = now
    text = json.dumps(line, default=str, indent=1)[:MAX_TEXT]
    try:
        resp = requests.post(
            os.environ["ONCALL_URL"],
            headers={
                "Authorization": f"Bearer {os.environ['ONCALL_TOKEN']}",
                "anthropic-version": API_VERSION,
                "Content-Type": "application/json",
            },
            json={"text": text},
            timeout=10,
        )
        resp.raise_for_status()
    except requests.RequestException as e:
        # The type and status only: the message would carry the URL.
        status = getattr(getattr(e, "response", None), "status_code", None)
        _log.warning("page not sent: %s %s", type(e).__name__, status or "")
        return False
    return True
