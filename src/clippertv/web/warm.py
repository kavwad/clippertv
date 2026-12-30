"""Keeps the web app ready, so no visitor waits for something it could have
done beforehand.

A thread in each web container on Modal beats every ``BEAT`` seconds with one
tiny query. That keeps a database connection open (Turso drops idle ones, and
opening one costs a round trip), and shows when the derived tables have been
rebuilt. The first beat, and any that sees a new rebuild, reads every rider's
dashboard numbers into the memory page loads use (``QueryLayer.snapshot``),
which a deploy starts empty and a rebuild makes out of date.

Everything here is a head start. When it fails, pages read for themselves and
the next beat tries again, so failures are logged and never page.
"""

from __future__ import annotations

import os
import threading
import time

from clippertv import logs
from clippertv.data.queries import QueryLayer
from clippertv.data.user_store import UserStore
from clippertv.web.auth import get_identity
from clippertv.web.deps import get_queries, get_user_store
from clippertv.web.routes import dashboard_context, read_now, templates

BEAT = 10.0  # seconds; well inside db.MAX_IDLE
# A first import rebuilds every few seconds: don't read everyone's rides after
# each one.
FILL_GAP = 60.0


def fill(ql: QueryLayer, store: UserStore) -> int:
    """Read what every rider's dashboard shows. Returns how many riders."""
    riders = store.get_riders()
    for user, cards in riders:
        shown = [c for c in cards if not c.hidden]
        fresh, _sharing, people, _known = read_now(user, shown, ql, store)
        dashboard_context(user, shown, ql.snapshot(fresh.rebuilt), fresh, people)
    return len(riders)


class Heartbeat:
    """One container's beats: which rebuild its memory is filled from."""

    def __init__(self) -> None:
        self._filled: int | None = None
        self._filled_at = 0.0

    def beat(self, ql: QueryLayer, store: UserStore) -> None:
        rebuilt = ql.rebuilt()
        if rebuilt == self._filled:
            return
        now = time.monotonic()
        if self._filled is not None and now - self._filled_at < FILL_GAP:
            return
        # Set first: a rider whose numbers can't be read isn't retried on
        # every beat.
        self._filled, self._filled_at = rebuilt, now
        with logs.event("warm", rebuilt=rebuilt):
            try:
                logs.annotate(riders=fill(ql, store))
            except Exception as e:
                logs.annotate(failed=f"{type(e).__name__}: {e}"[:300])

    def run(self) -> None:
        for name in ("dashboard.html", "settings.html"):
            templates.get_template(name)  # compiled once, then kept
        get_identity().prepare()
        while True:
            try:
                self.beat(get_queries(), get_user_store())
            except Exception as e:
                with logs.event("warm", failed=f"{type(e).__name__}: {e}"[:300]):
                    pass
            time.sleep(BEAT)


def start() -> None:
    """Start beating, on Modal only: tests and local runs don't need it."""
    if os.getenv("MODAL_IS_REMOTE") == "1":
        threading.Thread(target=Heartbeat().run, name="warm", daemon=True).start()
