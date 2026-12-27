"""Weeks of made-up riders' lives, a morning at a time, with the real email job.

Each morning at 5 Clipper is fetched for everyone whose password works, and at 8
and 9 the emails go out, as in ``modal_app.py``. ``Replay.inbox`` is what landed
where.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta

from clippertv.config import LOCAL_TZ
from clippertv.data.db import Database
from clippertv.data.models import User
from clippertv.data.queries import QueryLayer
from clippertv.derive.rebuild import rebuild
from clippertv.mail.run import run_emails
from clippertv.mail.send import Message
from tests.scenarios import World


def utc(day: date, hour: int, minute: int = 0) -> datetime:
    """That Bay Area time as naive UTC, the way it's stored."""
    at = datetime(day.year, day.month, day.day, hour, minute, tzinfo=LOCAL_TZ)
    return at.astimezone(UTC).replace(tzinfo=None)


@dataclass
class Mail:
    at: datetime
    kind: str
    message: Message

    @property
    def day(self) -> date:
        return self.at.replace(tzinfo=UTC).astimezone(LOCAL_TZ).date()


@dataclass
class Replay:
    world: World
    # Riders Clipper turns away, or doesn't answer for.
    refused: set[str] = field(default_factory=set)
    down: set[str] = field(default_factory=set)
    inbox: list[Mail] = field(default_factory=list)
    outage: Exception | None = None  # what sending raises, if anything
    lost: Exception | None = None  # raised after the email has gone

    def __post_init__(self) -> None:
        self.db = Database(lambda: self.world.conn)
        self.store = self.world.store
        self.ql = QueryLayer(self.world.conn)
        self.rebuild(utc(self.world.today, 5))

    # The job's sender.
    def send(self, message: Message) -> str:
        if self.outage:
            raise self.outage
        kind = message.key.partition(":")[0]
        self.inbox.append(Mail(self._now, kind, message))
        if self.lost:
            raise self.lost
        return "id"

    def emails(self, now: datetime, **options):
        self._now = now
        return run_emails(self.db, self.store, self.ql, self, now, **options)

    def fetch(self, day: date) -> None:
        for user in self.store.get_all_users_with_credentials():
            if user.needs_reauth and day.weekday() != 0:
                continue
            if user.id in self.refused:
                self.store.record_fetch_failure(user.id, flag_reauth_at=3)
            elif user.id in self.down:
                self.store.record_fetch_failure(user.id, flag_reauth_at=None)
            else:
                self.store.record_fetch_success(user.id, utc(day, 5))

    def days(
        self,
        first: date,
        last: date,
        events: dict[date, Callable[[], object]] | None = None,
    ) -> list[Mail]:
        """Live through these days. ``events`` happen at noon."""
        for n in range((last - first).days + 1):
            day = first + timedelta(days=n)
            self.fetch(day)
            self.emails(utc(day, 8))
            self.emails(utc(day, 9))
            if events and day in events:
                events[day]()
                self.rebuild(utc(day, 13))
        return self.inbox

    def rebuild(self, at: datetime) -> None:
        rebuild(self.db)
        self.world.conn.execute("UPDATE rebuild_log SET finished_at = ?", [str(at)])

    def ask(self, asker: User, rider: User, at: datetime) -> None:
        """Ask to race through the rider's link."""
        self.store.invite_to_compare(asker, rider.email, via_handle=rider.handle)
        self.world.conn.execute(
            "UPDATE comparison_shares SET created_at = ? WHERE inviter_user_id = ?"
            " AND status = 'pending'",
            [at.isoformat(), asker.id],
        )

    def got(self, user: User) -> list[tuple[str, str]]:
        """(day, kind) of each email a rider got."""
        return [(f"{m.day:%b} {m.day.day}", m.kind) for m in self.to(user)]

    def to(self, user: User) -> list[Mail]:
        return [m for m in self.inbox if m.message.to == user.email]


def per_day(inbox: Iterable[Mail]) -> int:
    """The most emails anyone got in one day."""
    counts: dict[tuple[str, date], int] = {}
    for mail in inbox:
        key = mail.message.to, mail.day
        counts[key] = counts.get(key, 0) + 1
    return max(counts.values(), default=0)
