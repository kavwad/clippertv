"""``/inbound/email``: forwarded receipts, posted by the tap Email Worker.

Not behind Cloudflare Access: the Worker calls the Modal origin directly. The
address's token is the credential: posting here can do no more than emailing
that address could. When ``INBOUND_SECRET`` is set, a request must also carry it
as a bearer token, so only the Worker gets through. Answers 404 for an address
no rider has, so the Worker can bounce the mail.
"""

from __future__ import annotations

import hmac

from fastapi import APIRouter, Depends, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse

from clippertv import logs
from clippertv.config import EnvConfig
from clippertv.data.db import Database
from clippertv.derive.background import request_rebuild
from clippertv.ingest.tap import MAX_MESSAGE_BYTES, receive
from clippertv.web.deps import get_db

router = APIRouter()

RECIPIENT_HEADER = "x-tap-recipient"


def _authorized(request: Request) -> bool:
    secret = EnvConfig.INBOUND_SECRET
    if not secret:
        return True
    given = request.headers.get("authorization", "").removeprefix("Bearer ")
    return hmac.compare_digest(given.encode(), secret.encode())


@router.post("/inbound/email")
async def inbound_email(request: Request, db: Database = Depends(get_db)):
    if not _authorized(request):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    recipient = request.headers.get(RECIPIENT_HEADER, "")
    raw = b""
    async for chunk in request.stream():
        raw += chunk
        if len(raw) > MAX_MESSAGE_BYTES:
            return JSONResponse({"error": "too big"}, status_code=413)
    outcome = await run_in_threadpool(receive, db, recipient, raw, EnvConfig.TAP_DOMAIN)
    logs.annotate(tap_outcome=outcome, tap_bytes=len(raw))
    if outcome == "stored":
        await run_in_threadpool(request_rebuild)
    status = 404 if outcome == "unknown-address" else 200
    return JSONResponse({"outcome": outcome}, status_code=status)
