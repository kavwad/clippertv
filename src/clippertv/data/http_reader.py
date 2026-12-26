"""Reads from Turso over plain HTTP, for the web app.

The libsql package holds Python's global lock for as long as a statement
takes, so while one page waits on the database, nothing else in the process
runs: other riders' pages and static files wait with it. ``requests`` lets go of
the lock while it waits, so pages load side by side. It also takes half as long
(libsql makes two round trips per statement: 73 ms against 37 from Modal's
us-west, Dec 2026) and times out, which libsql doesn't.

This speaks Turso's documented HTTP API (``POST /v2/pipeline``), one statement
per request. Only reads outside a transaction come this way (``Database``);
writes stay on libsql. The ingest and the rebuild read whole tables, which the
API may refuse as too large, so they stay on libsql too.
"""

from __future__ import annotations

import base64
from collections.abc import Sequence
from typing import Any

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

_TIMEOUT = (5, 20)  # seconds to connect, and to wait for an answer


class HttpReader:
    """Runs one SELECT at a time; safe to share between threads."""

    def __init__(self, url: str, token: str) -> None:
        host = url.split("://", 1)[-1].rstrip("/")
        self._url = f"https://{host}/v2/pipeline"
        self._session = requests.Session()
        self._session.headers["Authorization"] = f"Bearer {token}"
        # Reads are safe to repeat, on a dropped connection or a passing 5xx.
        retry = Retry(
            total=2,
            backoff_factor=0.1,
            status_forcelist=(502, 503, 504),
            allowed_methods=None,
        )
        self._session.mount("https://", HTTPAdapter(pool_maxsize=20, max_retries=retry))

    def __call__(self, sql: str, params: Sequence[Any] = ()) -> list[tuple]:
        """The statement's rows. A refused one raises ValueError, as libsql does."""
        stmt = {"sql": sql, "args": [_encode(p) for p in params]}
        response = self._session.post(
            self._url,
            json={"requests": [{"type": "execute", "stmt": stmt}, {"type": "close"}]},
            timeout=_TIMEOUT,
        )
        response.raise_for_status()
        result = response.json()["results"][0]
        if result["type"] != "ok":
            raise ValueError(result["error"]["message"])
        rows = result["response"]["result"]["rows"]
        return [tuple(_decode(cell) for cell in row) for row in rows]


def _encode(value: Any) -> dict[str, Any]:
    if value is None:
        return {"type": "null"}
    if isinstance(value, int):  # bools too, as 0 and 1
        return {"type": "integer", "value": str(int(value))}
    if isinstance(value, float):
        return {"type": "float", "value": value}
    if isinstance(value, bytes):
        return {"type": "blob", "base64": base64.b64encode(value).decode()}
    if isinstance(value, str):
        return {"type": "text", "value": value}
    raise TypeError(f"Can't send a {type(value).__name__} to the database")


def _decode(cell: dict[str, Any]) -> Any:
    kind = cell["type"]
    if kind == "null":
        return None
    if kind == "integer":
        return int(cell["value"])
    if kind == "float":
        return float(cell["value"])
    if kind == "blob":
        data = cell["base64"]  # sent without padding
        return base64.b64decode(data + "=" * (-len(data) % 4))
    return cell["value"]
