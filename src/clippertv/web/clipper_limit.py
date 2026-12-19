"""A cap on how often the web app signs in to clippercard.com.

Connecting Clipper and refreshing cards each send a real login to Clipper
from our server. Without a cap, anyone who can sign in here could use the
Connect form to try stolen Clipper passwords one after another, and Clipper
would see them all coming from us, which could get the daily import blocked.

Counts live in memory, per container. The dashboard usually runs on one, so
that is close enough; a second container would allow up to twice as many.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from collections.abc import Callable

# Per user: enough for a few typos and a retry, not for trying a list.
PER_USER = 6
# Across everyone: well above a busy hour of real signups.
GLOBAL = 60
WINDOW_SECONDS = 3600.0


class LoginLimiter:
    """Sliding-window limits on Clipper logins, per user and overall."""

    def __init__(
        self,
        per_user: int = PER_USER,
        overall: int = GLOBAL,
        window: float = WINDOW_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.per_user = per_user
        self.overall = overall
        self.window = window
        self._clock = clock
        self._lock = threading.Lock()
        self._by_user: dict[str, deque[float]] = {}
        self._all: deque[float] = deque()

    def _trim(self, times: deque[float], now: float) -> None:
        while times and now - times[0] >= self.window:
            times.popleft()

    def allow(self, user_id: str) -> bool:
        """Count a login attempt for ``user_id``; False if it is over a limit."""
        with self._lock:
            now = self._clock()
            mine = self._by_user.setdefault(user_id, deque())
            self._trim(mine, now)
            self._trim(self._all, now)
            if len(mine) >= self.per_user or len(self._all) >= self.overall:
                return False
            mine.append(now)
            self._all.append(now)
            # Forget users with nothing left in the window.
            for uid in [u for u, t in self._by_user.items() if not t]:
                del self._by_user[uid]
            return True


_limiter = LoginLimiter()


def get_login_limiter() -> LoginLimiter:
    return _limiter
