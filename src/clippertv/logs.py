"""One logger, and one wide event per unit of work.

Every log line ClipperTV writes goes through here. Instead of a trail of
"fetching...", "got 12 rows", "done" lines, each unit of work (a web request,
one user's Clipper fetch, an ingest run, a rebuild) emits a single structured
event when it ends, carrying everything learned along the way: who, what,
how many, how long, and how it ended. One search then tells the whole story of
a request or a fetch, and can count across all of them.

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

Three levels: info; warning for trouble the app handled by itself
(``trouble()``); error for anything that needs a look. In production an error
pages the on-call Claude (``paging.py``).

What never goes in a log: Clipper sign-in emails, passwords, tokens, card
numbers, email bodies. Riders are identified by user id. An exception's own
text can carry any of these (a failed request's URL, a cell of a rider's CSV),
so it only goes in a log as ``describe()`` gives it.
"""

from __future__ import annotations

import contextlib
import contextvars
import json
import logging
import os
import re
import sys
import threading
import time
import traceback
import uuid
from collections.abc import Generator, Iterator
from datetime import UTC, datetime
from typing import Any

from pydantic import ValidationError
from requests import RequestException

# Every event the app logs, and when. Names are an interface (the on-call and saved
# searches key on them): add one here first. tests/test_logs.py holds the code to it.
EVENTS = {
    "auth.misconfigured": "error: half of the Cloudflare Access settings are missing",
    "backup": "one nightly backup",
    "clipper.day_full": "error: one day has more rides than a download can hold",
    "email.compose_failed": "error: one rider's email couldn't be written",
    "email.import": "one new rider told their rides are in",
    "email.refused": "error: Resend won't take an email",
    "email.run": "the morning's emails to riders",
    "growth.check": "the daily look at the limits we could outgrow",
    "growth.limit": "error: a limit came close",
    "import.retry": "one look for new riders whose history came back empty",
    "ingest.cron": "the daily ingest, and what the health check was told",
    "ingest.gaps_unfilled": "error: days of a rider's history Clipper keeps failing",
    "ingest.orders_stale": "error: a rider's orders have gone unread for a week",
    "ingest.run": "one run over all its accounts, or over saved files",
    "ingest.user": "one attempt at one rider's fetch",
    "keep_warm": "the dashboard's warm pool set for the time of day",
    "lyft.import": "Lyft Bike files loaded by hand",
    "rebuild": "one rebuild of the derived tables",
    "request": "one web request",
    "spawn.failed": "error: a background job wouldn't start",
    "stations.lines": "the bus line list refreshed",
    "stations.refresh": "stations, distances and fares refreshed",
    "warm": "riders' numbers read into a web container's memory",
}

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


def _level_name(level: int) -> str:
    if level >= logging.ERROR:
        return "error"
    return "warning" if level >= logging.WARNING else "info"


class _JsonFormatter(logging.Formatter):
    """One JSON object per line: time, level, environment, then the event."""

    def format(self, record: logging.LogRecord) -> str:
        line: dict[str, Any] = {
            "time": datetime.fromtimestamp(record.created, UTC).isoformat(
                timespec="milliseconds"
            ),
            "level": _level_name(record.levelno),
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
            line["message"] = scrub(record.getMessage())
            if record.exc_info:
                line["error"] = _error_fields(record.exc_info[1])
        return json.dumps(line, default=str, separators=(",", ":"))


class _TextFormatter(logging.Formatter):
    """``key=value`` on one line, for a person at a terminal."""

    def format(self, record: logging.LogRecord) -> str:
        fields = getattr(record, "fields", None)
        if fields is None:
            fields = {"event": record.name, "message": scrub(record.getMessage())}
        flat = dict(_flatten(fields))
        stack = flat.pop("error.stack", None)
        head = flat.pop("event", "")
        parts = [f"{k}={_quote(v)}" for k, v in flat.items()]
        name = _level_name(record.levelno)
        level = "" if name == "info" else f"{name.upper()} "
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


def in_production() -> bool:
    """Whether this is the live app, not the preview, a test or a laptop."""
    return _environment("")["environment"] == "production"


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


# What an error's text can carry that a log must not, and what stands in for it.
_PRIVATE = [
    # A URL keeps its host: the path or the query can be the secret.
    (
        re.compile(r"\b(\w+://)(?:[^\s/@]*@)?([^\s/?#'\"`<>)]+)[^\s'\"`<>)]*"),
        r"\1\2/...",
    ),
    # urllib3 gives the path apart from its host.
    (re.compile(r"(\burl: )\S+"), r"\1/..."),
    (re.compile(r"(?<![\w/])/[^\s'\"]*\?[^\s'\")]*"), "/..."),
    (re.compile(r"[^\s@<>'\"(:=]+@[\w-]+(?:\.[\w-]+)+"), "<email>"),
    (re.compile(r"\beyJ[\w-]+(?:\.[\w-]*)*"), "<token>"),
    (re.compile(r"\b(Bearer|Basic) +[^\s'\"]+", re.IGNORECASE), r"\1 <token>"),
    (re.compile(r"\d{8,}"), "<number>"),  # a card or account number
]
_QUOTED = re.compile(r"'(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\"")


def scrub(text: str) -> str:
    """``text`` without the URLs' paths, emails, tokens and long numbers in it."""
    for pattern, stand_in in _PRIVATE:
        text = pattern.sub(stand_in, text)
    return text


def _message(exc: BaseException) -> str:
    """What an exception says, less anything private it may quote."""
    if isinstance(exc, RequestException):
        # Its own text is mostly the URL and the library's nested errors.
        status = getattr(exc.response, "status_code", None)
        return f"HTTP {status}" if status else "no answer"
    if isinstance(exc, ValidationError):
        # Pydantic's text quotes the input it refused.
        problems = exc.errors(include_input=False, include_url=False)
        return "; ".join(
            f"{'.'.join(map(str, p['loc']))}: {p['type']}" for p in problems
        )[:500]
    text = str(exc)
    if isinstance(exc, ValueError) and not text.startswith("Hrana"):
        # These quote what couldn't be read, such as a cell of a rider's CSV.
        # Turso's (Hrana is its protocol) quote only the SQL error.
        text = _QUOTED.sub("'...'", text)
    return scrub(text)[:500]


def describe(exc: BaseException) -> str:
    """An exception as a log may carry it: its type, and its text made safe."""
    return f"{type(exc).__name__}: {_message(exc)}"


def _stack(exc: BaseException) -> str:
    """The traceback with each exception in the chain as ``describe()`` gives it."""
    parts: list[str] = []
    seen: set[int] = set()
    link: BaseException | None = exc
    while link is not None and id(link) not in seen:
        seen.add(id(link))
        frames = "".join(traceback.format_tb(link.__traceback__))
        parts.append(f"Traceback (most recent call last):\n{frames}{describe(link)}")
        hidden = link.__suppress_context__
        link = link.__cause__ or (None if hidden else link.__context__)
    return "\n\nwhich came from:\n\n".join(parts)


def _error_fields(exc: BaseException | None) -> dict[str, Any]:
    if exc is None:
        return {}
    return {"type": type(exc).__name__, "message": _message(exc), "stack": _stack(exc)}


def _emit(fields: dict[str, Any], level: int) -> None:
    _LOGGER.log(level, "", extra={"fields": fields})


class Event(dict[str, Any]):
    """A wide event being filled in; emitted once by ``event()``."""

    def __init__(self, name: str, **fields: Any) -> None:
        super().__init__(event=name, **fields)
        self.troubled = False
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
        level = logging.WARNING if ev.troubled else logging.INFO
        _emit(dict(ev), logging.ERROR if error else level)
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


def warn() -> None:
    """Make the open event a warning: something failed and the code went on without
    it. The caller puts what it was in a field. It never pages."""
    ev = _current.get()
    if ev is not None:
        ev.troubled = True


def trouble(field: str, exc: BaseException) -> None:
    """``warn()`` with the exception described in ``field``."""
    annotate(**{field: describe(exc)})
    warn()


def error(name: str, exc: BaseException | None = None, **fields: Any) -> None:
    """A one-off error event: something went wrong beside the work itself.

    Inside an open event, that event and those around it are marked
    (``alerts``), so the outermost pages when it ends even if its own work
    succeeded; outside one, this pages itself.
    """
    if exc is not None:
        fields["error"] = _error_fields(exc)
    line = {"event": name, **fields}
    _emit(line, logging.ERROR)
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
