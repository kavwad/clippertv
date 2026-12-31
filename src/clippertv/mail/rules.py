"""Which emails a rider is due, and why nobody gets too many.

Pure functions of what's stored and the time, so ``tests/mail`` can replay
weeks of made-up riders. The rules:

- One email a day at most. Account trouble first, then race requests, then the
  month, which has days to spare; on its last days it goes first.
- A wrong Clipper password is one email, however long it stays wrong.
- Each person who asks to race is one email, ever, even if they ask again. So is
  each who starts one through the rider's link, unless they've seen the banner.
- The month goes out from the 3rd, since Clipper posts some rides late, and
  waits for a rider's data until the 7th. After that it's old news.
- A first import is emailed only if its rider hasn't come back to look. One that
  found nothing waits a day, since Clipper can have the rides hours later.
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Literal

from clippertv.config import LOCAL_TZ
from clippertv.data.models import ClipperCard, User
from clippertv.ingest.bankcard import due_for_upload
from clippertv.mail.store import Logged

MONTH_FROM, MONTH_TO = 3, 7  # days of the month
MONTH_FIRST = 6  # from this day the month goes ahead of everything else
# Clipper can send an empty history, then all of it (scheduler/first_import.py).
EMPTY_FOR = timedelta(days=1)
IMPORT_NEWS = timedelta(days=3)  # how long a finished import is worth a word
ASKS_LAST = timedelta(days=14)  # older race requests aren't brought up
PASSWORD_REST = timedelta(days=14)  # between two emails about one password
IMPORT_FAILURES = 2  # the first is retried the next morning without a word

Kind = Literal[
    "password",
    "import-failed",
    "import-done",
    "import-empty",
    "race",
    "joined",
    "month",
    "upload",
]

# The switch in Settings that each kind answers to.
SWITCH_FOR: dict[Kind, str] = {
    "password": "account",
    "import-failed": "account",
    "import-done": "account",
    "import-empty": "account",
    "race": "race",
    "joined": "race",
    "month": "month",
    "upload": "month",
}


@dataclass(frozen=True)
class Ask:
    """Someone who asked the rider to race, or started one through their link."""

    asker_id: str
    name: str
    at: datetime  # naive UTC


@dataclass(frozen=True)
class Rider:
    """All the rules need to know about someone."""

    user: User
    cards: Sequence[ClipperCard] = ()  # the ones they show
    has_clipper_rides: bool = False  # on any card, hidden ones too
    asks: Sequence[Ask] = ()  # waiting for an answer
    joined: Sequence[Ask] = ()  # racing already, and the rider hasn't seen it
    log: Sequence[Logged] = ()
    off: frozenset[str] = frozenset()  # switches

    def done(self, key: str, now: datetime) -> bool:
        return any(entry.key == key and entry.settled(now) for entry in self.log)

    def last(self, kind: Kind) -> Logged | None:
        sent = [e for e in self.log if e.kind == kind and e.status == "sent"]
        return max(sent, key=lambda e: e.at, default=None)


@dataclass(frozen=True)
class Due:
    """An email to send, unless it turns out there's nothing to say."""

    kind: Kind
    keys: tuple[str, ...]  # what it's about; none may have been sent before
    period: str = ""  # 'YYYY-MM' for the month
    asks: tuple[Ask, ...] = ()
    # Bank cards whose rides for the month aren't all in.
    waiting_on: tuple[ClipperCard, ...] = ()


def local_day(at: datetime) -> date:
    """The Bay Area date of a naive UTC time."""
    return at.replace(tzinfo=UTC).astimezone(LOCAL_TZ).date()


def due(rider: Rider, now: datetime) -> list[Due]:
    """What the rider could be sent now (naive UTC), most pressing first.

    Only the first one with something to say goes out.
    """
    today = local_day(now)
    if any(e.status == "sent" and local_day(e.at) == today for e in rider.log):
        return []
    found = [
        _password(rider, now),
        _import_failed(rider),
        import_done(rider, now),
        _import_empty(rider, now),
        _race(rider, now),
        _joined(rider, now),
        *_month(rider, now, today),
    ]
    kept = [
        d
        for d in found
        if d
        and SWITCH_FOR[d.kind] not in rider.off
        and not any(rider.done(key, now) for key in d.keys)
    ]
    if today.day >= MONTH_FIRST:
        kept.sort(key=lambda d: SWITCH_FOR[d.kind] != "month")
    return kept


def _login(user: User) -> str:
    """Names the stored Clipper login: a new one each time it's entered."""
    return hashlib.sha256((user.credentials_encrypted or "").encode()).hexdigest()[:12]


def _password(rider: Rider, now: datetime) -> Due | None:
    user = rider.user
    if not (user.needs_reauth and user.credentials_encrypted):
        return None
    login = f"password:{user.id}:{_login(user)}:"
    failed = rider.last("import-failed")
    if failed and now - failed.at < timedelta(days=3):
        return None  # they've just heard that Clipper isn't working
    told = [e for e in rider.log if e.key.startswith(login) and e.settled(now)]
    if any(now - e.at < PASSWORD_REST for e in told):
        return None  # it worked again in between, and may well again
    since = user.last_fetched_at
    return Due("password", (f"{login}{since:%Y%m%d}" if since else f"{login}never",))


def _import_failed(rider: Rider) -> Due | None:
    user = rider.user
    stuck = (
        user.credentials_encrypted
        and user.last_fetched_at is None
        and user.fetch_failures >= IMPORT_FAILURES
        and not user.needs_reauth  # the password email says what to do
    )
    key = f"import-failed:{user.id}:{_login(user)}"
    return Due("import-failed", (key,)) if stuck else None


def import_done(rider: Rider, now: datetime) -> Due | None:
    user = rider.user
    done = user.import_done_at
    if done is None or user.import_seen_at or not rider.has_clipper_rides:
        return None
    # Someone told there was nothing hears whenever that changes.
    if now - done > IMPORT_NEWS and not rider.last("import-empty"):
        return None
    return Due("import-done", (f"import-done:{user.id}:{done:%Y%m%d}",))


def _import_empty(rider: Rider, now: datetime) -> Due | None:
    done = rider.user.import_done_at
    if done is None or rider.has_clipper_rides:
        return None
    if not EMPTY_FOR <= now - done <= IMPORT_NEWS:
        return None
    if any(card.kind != "clipper" for card in rider.cards):
        return None  # they know where their rides are
    return Due("import-empty", (f"import-empty:{rider.user.id}:{done:%Y%m%d}",))


def _race(rider: Rider, now: datetime) -> Due | None:
    return _people("race", rider, rider.asks, now)


def _joined(rider: Rider, now: datetime) -> Due | None:
    return _people("joined", rider, rider.joined, now)


def _people(kind: Kind, rider: Rider, asks: Sequence[Ask], now: datetime) -> Due | None:
    """One email for everyone the rider hasn't been told about."""
    keyed = {
        f"{kind}:{rider.user.id}:{ask.asker_id}": ask
        for ask in asks
        if now - ask.at < ASKS_LAST
    }
    new = {key: ask for key, ask in keyed.items() if not rider.done(key, now)}
    return Due(kind, tuple(new), asks=tuple(new.values())) if new else None


def _month(rider: Rider, now: datetime, today: date) -> list[Due]:
    if not MONTH_FROM <= today.day <= MONTH_TO or not rider.cards:
        return []
    user = rider.user
    if user.import_done_at and now - user.import_done_at < IMPORT_NEWS:
        return []  # they've just seen it all
    start = today.replace(day=1)
    before = (start - timedelta(days=1)).replace(day=1)
    period = f"{before:%Y-%m}"

    clipper = any(c.kind == "clipper" for c in rider.cards)
    if clipper or user.credentials_encrypted:
        fetched = local_day(user.last_fetched_at) if user.last_fetched_at else None
        if user.credentials_encrypted:
            # The 2nd's fetch has the 1st's stragglers.
            if fetched is None or fetched <= start:
                return []
        elif fetched and before <= fetched <= start:
            return []  # disconnected partway through the month
        else:
            clipper = bool(fetched and fetched > start)
    waiting = tuple(due_for_upload(rider.cards, now))
    banks = [c for c in rider.cards if c.kind == "bank"]
    if waiting and not clipper and len(waiting) == len(banks):
        # Every ride they'd have is on a card we haven't heard about. Ask once,
        # not month after month: only those who kept it up until now.
        first = datetime(before.year, before.month, 1)
        if any(c.uploaded_at and c.uploaded_at >= first for c in waiting):
            key = f"upload:{user.id}:{period}"
            return [Due("upload", (key,), period, waiting_on=waiting)]
        return []
    return [Due("month", (f"month:{user.id}:{period}",), period, waiting_on=waiting)]
