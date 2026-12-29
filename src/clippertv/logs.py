"""One logger, and one wide event per unit of work.

Every log line ClipperTV writes goes through here. Instead of a trail of
"fetching...", "got 12 rows", "done" lines, each unit of work (a web request,
one user's Clipper fetch, an ingest run, a rebuild) emits a single structured
event when it ends, carrying everything learned along the way: who, what,
how many, how long, and how it ended. See
``.claude/skills/logging-best-practices`` for the reasoning.

    with logs.event("rebuild", trigger="upload") as ev:
        built = rebuild(db)
        ev["boardings"] = len(built.boardings)

The event is emitted once, when the block exits, with ``duration_ms`` and an
``outcome`` (``ok``, or ``error`` with the exception's type, message and
traceback, after which the exception carries on). Code deeper down adds to
whichever event is open with ``annotate()`` / ``incr()``, without being handed
it: the database counts its queries into the request that made them.

Every line carries the environment (service, commit, region, container), so a
line can be tied to the deploy that wrote it. Output is one JSON object per
line, or ``key=value`` text on a terminal (or with ``LOG_FORMAT=text``).

Two levels only: info, and error for anything that needs a look. In production
an error pages the on-call Claude (``paging.py``).

What never goes in a log: Clipper sign-in emails, passwords, tokens, card
numbers, email bodies. Riders are identified by user id.
"""

from __future__ import annotations

import contextlib
import contextvars
import json
import logging
import os
import sys
import threading
import time
import traceback
import uuid
from collections.abc import Generator, Iterator
from datetime import UTC, datetime
from typing import Any

_LOGGER = logging.getLogger("clippertv")

# Fields added to every line: which code, where. Set by ``configure``.
_env: dict[str, str] = {}

_current: contextvars.ContextVar[Event | None] = contextvars.ContextVar(
    "clippertv_event", default=None
)


def _environment(service: str) -> dict[str, str]:
    """Where this process runs, from what Modal and the deploy put in env."""
    if os.getenv("CLIPPERTV_PREVIEW") == "1":
        stage = "preview"
    elif os.getenv("MODAL_IS_REMOTE") == "1":
        stage = "production"
    else:
        stage = "local"
    env = {
        "service": service,
        "environment": stage,
        "commit": os.getenv("GIT_COMMIT", "")[:12],
        "region": os.getenv("MODAL_REGION", ""),
        "cloud": os.getenv("MODAL_CLOUD_PROVIDER", ""),
        "instance": os.getenv("MODAL_TASK_ID", ""),
    }
    return {k: v for k, v in env.items() if v}


class _JsonFormatter(logging.Formatter):
    """One JSON object per line: time, level, environment, then the event."""

    def format(self, record: logging.LogRecord) -> str:
        line: dict[str, Any] = {
            "time": datetime.fromtimestamp(record.created, UTC).isoformat(
                timespec="milliseconds"
            ),
            "level": "error" if record.levelno >= logging.ERROR else "info",
            **_env,
        }
        fields = getattr(record, "fields", None)
        if fields is not None:
            line.update(fields)
        else:
            # A library's own log line (uvicorn, requests): kept, in the same
            # shape, so nothing is lost and nothing breaks the JSON stream.
            line["event"] = "library"
            line["logger"] = record.name
            line["message"] = record.getMessage()
            if record.exc_info:
                line["error"] = _error_fields(record.exc_info[1])
        return json.dumps(line, default=str, separators=(",", ":"))


class _TextFormatter(logging.Formatter):
    """``key=value`` on one line, for a person at a terminal."""

    def format(self, record: logging.LogRecord) -> str:
        fields = getattr(record, "fields", None)
        if fields is None:
            fields = {"event": record.name, "message": record.getMessage()}
        flat = dict(_flatten(fields))
        stack = flat.pop("error.stack", None)
        head = flat.pop("event", "")
        parts = [f"{k}={_quote(v)}" for k, v in flat.items()]
        level = "ERROR " if record.levelno >= logging.ERROR else ""
        text = f"{level}{head} " + " ".join(parts)
        return f"{text}\n{stack}" if stack else text


def _flatten(fields: dict[str, Any], prefix: str = "") -> Iterator[tuple[str, Any]]:
    for key, value in fields.items():
        if isinstance(value, dict):
            yield from _flatten(value, f"{prefix}{key}.")
        else:
            yield f"{prefix}{key}", value


def _quote(value: Any) -> str:
    text = value if isinstance(value, str) else json.dumps(value, default=str)
    return json.dumps(text) if (" " in text or not text) else text


def configure(service: str, *, level: int = logging.INFO) -> None:
    """Send every log line to stderr in one format. Call once per process.

    ``service`` names the process (``web``, ``ingest``, ``rebuild``...). Safe
    to call again: the latest call wins.
    """
    _env.clear()
    _env.update(_environment(service))
    text = os.getenv("LOG_FORMAT", "").lower() == "text" or (
        os.getenv("LOG_FORMAT", "").lower() != "json" and sys.stderr.isatty()
    )
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(_TextFormatter() if text else _JsonFormatter())
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level)
    # Our requests middleware writes one event per request; uvicorn's own
    # access line (local dev) would be a second, thinner one.
    logging.getLogger("uvicorn.access").disabled = True
    # A 401 retry or a connection pool note is not worth a line of its own.
    for noisy in ("urllib3", "hpack", "httpx", "httpcore"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def _error_fields(exc: BaseException | None) -> dict[str, Any]:
    if exc is None:
        return {}
    return {
        "type": type(exc).__name__,
        "message": str(exc)[:500],
        "stack": "".join(traceback.format_exception(exc)).rstrip(),
    }


def _emit(fields: dict[str, Any], *, error: bool) -> None:
    _LOGGER.log(logging.ERROR if error else logging.INFO, "", extra={"fields": fields})


class Event(dict[str, Any]):
    """A wide event being filled in; emitted once by ``event()``."""

    def __init__(self, name: str, **fields: Any) -> None:
        super().__init__(event=name, **fields)
        self._lock = threading.Lock()

    def incr(self, key: str, amount: float = 1) -> None:
        """Add to a counter (``db.queries``, ``clipper.requests``...).

        A dotted key nests: ``db.ms`` is ``{"db": {"ms": ...}}`` in the line.
        """
        with self._lock:
            *parents, leaf = key.split(".")
            node: dict[str, Any] = self
            for part in parents:
                node = node.setdefault(part, {})
            total = node.get(leaf, 0) + amount
            node[leaf] = round(total, 1) if isinstance(total, float) else total

    def fail(self, error: str | BaseException, **fields: Any) -> None:
        """Mark the event an error without raising (a handled failure)."""
        self["outcome"] = "error"
        if isinstance(error, BaseException):
            self["error"] = _error_fields(error)
        else:
            self["error"] = {"message": error}
        self["error"].update(fields)


@contextlib.contextmanager
def event(name: str, **fields: Any) -> Generator[Event]:
    """Open a wide event for the block; emit it when the block ends.

    An exception marks it ``outcome=error`` (with the traceback) and carries
    on. Events nest: ``annotate()`` adds to the innermost open one.
    """
    ev = Event(name, **fields)
    token = _current.set(ev)
    start = time.perf_counter()
    try:
        yield ev
    except BaseException as exc:
        if not isinstance(exc, GeneratorExit):
            ev["outcome"] = "error"
            ev["error"] = _error_fields(exc)
        raise
    finally:
        _current.reset(token)
        ev.setdefault("outcome", "ok")
        ev["duration_ms"] = round((time.perf_counter() - start) * 1000, 1)
        error = ev["outcome"] == "error"
        _emit(dict(ev), error=error)
        # Only the outermost event pages, so one incident is one page: an inner
        # one hands its alerts to the event around it.
        outer = _current.get()
        if outer is not None:
            for alert in ev.get("alerts", []):
                _alert(outer, alert)
        elif error or "alerts" in ev:
            _page(dict(ev))


def _alert(ev: Event, name: str) -> None:
    """Mark an event so the outermost one pages, once per kind of alert."""
    alerts = ev.setdefault("alerts", [])
    if name not in alerts:
        alerts.append(name)


def current() -> Event | None:
    """The innermost open event, if any."""
    return _current.get()


def annotate(**fields: Any) -> None:
    """Add fields to the open event; does nothing outside one."""
    ev = _current.get()
    if ev is not None:
        ev.update(fields)


def incr(key: str, amount: float = 1) -> None:
    """Add to a counter on the open event; does nothing outside one."""
    ev = _current.get()
    if ev is not None:
        ev.incr(key, amount)


def info(name: str, **fields: Any) -> None:
    """A one-off event with no duration: something that happened, not work."""
    _emit({"event": name, **fields}, error=False)


def error(name: str, exc: BaseException | None = None, **fields: Any) -> None:
    """A one-off error event: something went wrong beside the work itself.

    Inside an open event, that event and those around it are marked
    (``alerts``), so the outermost pages when it ends even if its own work
    succeeded; outside one, this pages itself.
    """
    if exc is not None:
        fields["error"] = _error_fields(exc)
    line = {"event": name, **fields}
    _emit(line, error=True)
    ev = _current.get()
    if ev is not None:
        _alert(ev, name)
    else:
        _page(line)


def _page(line: dict[str, Any]) -> None:
    """Hand an error to the on-call (``paging.py``); never raises."""
    from clippertv import paging

    try:
        paging.page({**_env, **line})
    except Exception as exc:
        logging.getLogger("clippertv.paging").warning(
            "paging failed: %s", type(exc).__name__
        )


def new_request_id() -> str:
    return uuid.uuid4().hex[:16]


def fail(error: str | BaseException, **fields: Any) -> None:
    """Mark the open event an error without raising; nothing outside one."""
    ev = _current.get()
    if ev is not None:
        ev.fail(error, **fields)
