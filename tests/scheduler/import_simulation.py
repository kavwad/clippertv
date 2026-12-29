"""Months of daily imports against a pretend Clipper that misbehaves.

``simulate(seed)`` makes up riders and cards, breaks Clipper in every way seen
so far (and a few not), then leaves it alone for a while and reports what never
arrived. ``python -m tests.scheduler.import_simulation 200`` runs 200 of them.
"""

from __future__ import annotations

import random
import sys
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch

import libsql

from clippertv import logs
from clippertv.auth.crypto import CredentialEncryption
from clippertv.config import LOCAL_TZ
from clippertv.data.db import Database
from clippertv.data.migrate import migrate
from clippertv.data.user_store import UserStore
from clippertv.ingest import clipper
from clippertv.ingest.clipper import AccountCard, ClipperAuthError, ClipperUnavailable
from clippertv.scheduler import service

HEADER = (
    "ACCOUNT NUMBER,START DATE/TIME,END DATE/TIME,START LOCATION,"
    "END LOCATION,FARE,OPERATOR,PASS,TRIP ID"
)
STORM_DAYS = 60  # Clipper misbehaves
CALM_DAYS = 45  # then it doesn't, and everything should arrive
JOB_LIMIT = 3600  # seconds Modal lets the daily run take


class Clock:
    """The time in the simulation; downloads and sleeps move it."""

    def __init__(self, now: datetime) -> None:
        self.now = now

    def sleep(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)

    def monotonic(self) -> float:
        return self.now.timestamp()


@dataclass
class Ride:
    trip_id: str
    card: str
    at: datetime  # local
    posted: datetime  # UTC: when Clipper starts sending it


@dataclass
class Account:
    """One clippercard.com login. ``cards`` maps a card to when it was added."""

    email: str
    cards: dict[str, datetime]
    # New cards' history can take a while to load at Clipper (seen 2026-12-29).
    loads: dict[str, datetime] = field(default_factory=dict)


@dataclass
class Clipper:
    clock: Clock
    rng: random.Random
    accounts: dict[str, Account]
    rides: list[Ride]
    storm: bool = True
    outage: tuple[date, date] | None = None
    slow: tuple[date, date] | None = None
    dead_window: date | None = None
    requests: int = 0

    def _in(self, span: tuple[date, date] | None) -> bool:
        return bool(span and span[0] <= self.clock.now.date() <= span[1])

    def login(self, session, email: str, _password: str) -> None:
        self.clock.sleep(3)
        if self._in(self.outage):
            raise ClipperUnavailable("Could not get login page: 503")
        if self.storm and self.rng.random() < 0.05:
            raise ClipperAuthError("Login failed")
        session.csrf_token = "t"
        session.email = email
        cards = self.accounts[email].cards
        session.cards = [
            AccountCard(c) for c, added in cards.items() if added <= self.clock.now
        ]
        if self.storm and self.rng.random() < 0.05:
            session.cards = None  # a page we can't read

    def download(self, session, start: str, end: str, *, history: str = "trip") -> str:
        assert history == "trip"
        self.requests += 1
        first, last = date.fromisoformat(start), date.fromisoformat(end)
        assert first <= last
        self.clock.sleep(4 + (last - first).days / 15)
        if self._in(self.slow) and (last - first).days > 31:
            self.clock.sleep(400)  # every retry timing out
            raise ClipperUnavailable("read timed out")
        if self.dead_window and first <= self.dead_window <= last:
            raise ClipperUnavailable("CSV download failed: 500")
        if self.storm:
            luck = self.rng.random()
            if luck < 0.03:
                raise ClipperUnavailable("CSV download endpoint returned 404.")
            if luck < 0.04:
                return ""  # nothing, by mistake
            if luck < 0.05:
                return "SOMETHING,ELSE\n1,2\n"
        account = self.accounts[session.email]
        now = self.clock.now
        found = [
            r
            for r in self.rides
            if first <= r.at.date() <= last
            and r.posted <= now
            and account.cards.get(r.card, datetime.max.replace(tzinfo=UTC)) <= now
            and account.loads.get(r.card, now) <= now
        ]
        found.sort(key=lambda r: r.at, reverse=True)
        rows = [
            f"{r.card},{r.at:%m/%d/%Y %H:%M:%S},N/A,Judah,N/A,$2.85,Muni,Cash,"
            f"{r.trip_id}"
            for r in found[: clipper.ROW_CAP]
        ]
        return "\n".join([HEADER, *rows]) if rows else ""


@dataclass
class Report:
    seed: int
    missing: list[Ride]
    unexpected: list[str]
    quiet_requests: int  # on the quietest of the last ten days, all riders
    riders: int
    longest_run: float  # seconds

    @property
    def ok(self) -> bool:
        return (
            not self.missing
            and not self.unexpected
            and self.quiet_requests <= 2 * self.riders
            and self.longest_run < JOB_LIMIT
        )


def _rides(rng: random.Random, card: str, first: date, last: date) -> list[Ride]:
    """Months of heavy, light and no riding, some rides posted late."""
    rides = []
    day, n = first, 0
    while day <= last:
        rate = rng.choice([0, 0, 0.05, 0.4, 1.5, 4.5])
        until = min(last, day + timedelta(days=rng.randint(10, 150)))
        while day <= until:
            for _ in range(int(rate) + (rng.random() < rate % 1)):
                at = datetime(day.year, day.month, day.day, rng.randint(5, 23), 7)
                late = rng.choices([0.1, 1, 3, 12], [90, 7, 2, 1])[0]
                posted = at.replace(tzinfo=LOCAL_TZ) + timedelta(days=late)
                n += 1
                rides.append(Ride(f"{card}-{n}", card, at, posted.astimezone(UTC)))
            day += timedelta(days=1)
    return rides


def simulate(seed: int) -> Report:
    rng = random.Random(seed)
    start = datetime(2026, 12, 1, 13, tzinfo=UTC) + timedelta(days=rng.randint(0, 400))
    clock = Clock(start)
    end = start + timedelta(days=STORM_DAYS + CALM_DAYS)

    def moment(low: int, high: int) -> datetime:
        return start + timedelta(days=rng.randint(low, high), hours=rng.randint(0, 23))

    def span(low: int, high: int, longest: int) -> tuple[date, date]:
        first = moment(low, high).date()
        return first, first + timedelta(days=rng.randint(0, longest))

    accounts: dict[str, Account] = {}
    rides: list[Ride] = []
    for i in range(rng.randint(1, 5)):
        cards = {f"1000{i}0": start - timedelta(days=999)}
        if rng.random() < 0.5:  # added while we watch
            cards[f"1000{i}1"] = moment(1, STORM_DAYS)
        account = Account(f"rider{i}@example.com", cards)
        for card, added in cards.items():
            began = date(2023, 1, 1) + timedelta(days=rng.choice([0, 0, 300, 1100]))
            rides += _rides(rng, card, began, end.date())
            if rng.random() < 0.3:
                hours = rng.choice([1, 5, 30, 100])
                account.loads[card] = max(added, start) + timedelta(hours=hours)
        accounts[account.email] = account
    if len(accounts) > 1 and rng.random() < 0.3:  # two riders list one card
        accounts["rider0@example.com"].cards["100010"] = moment(1, STORM_DAYS)

    fake = Clipper(clock, rng, accounts, rides)
    if rng.random() < 0.4:
        fake.outage = span(5, STORM_DAYS - 10, 9)
    if rng.random() < 0.3:
        fake.slow = span(5, STORM_DAYS - 5, 3)
    if rng.random() < 0.3:  # one day Clipper can't serve until the storm ends
        fake.dead_window = date(2023, 1, 1) + timedelta(days=rng.randint(0, 1200))
    down = span(5, STORM_DAYS - 10, rng.choice([0, 3, 40]))  # our side, not running
    crash_on = {rng.randint(1, STORM_DAYS) for _ in range(3)}

    db = Database(lambda: libsql.connect(":memory:"))
    migrate(db.conn)
    store = UserStore(
        client=db, crypto=CredentialEncryption(CredentialEncryption.generate_key())
    )
    joins = {email: rng.choice([0, 0, 7, 30]) for email in accounts}

    class FakeDate(date):
        @classmethod
        def today(cls) -> date:
            return clock.now.date()

    class FakeDatetime(datetime):
        @classmethod
        def now(cls, tz=None) -> datetime:
            return clock.now.astimezone(tz) if tz else clock.now.replace(tzinfo=None)

    fake_time = SimpleNamespace(
        sleep=clock.sleep, monotonic=clock.monotonic, perf_counter=clock.monotonic
    )
    longest = 0.0
    quiet: list[int] = []
    name = service.__name__
    with (
        patch(f"{name}.date", FakeDate),
        patch(f"{name}.datetime", FakeDatetime),
        patch("clippertv.data.user_store.datetime", FakeDatetime),
        patch(f"{name}.time", fake_time),
        patch("clippertv.ingest.clipper.time", fake_time),
        patch(f"{name}.login", fake.login),
        patch(f"{name}._build_user_store", lambda: store),
        patch(f"{name}._rebuild", lambda: None),
        patch(f"{name}._read_card_types", lambda *_a, **_k: None),
        patch(f"{name}._read_orders", lambda *_a, **_k: []),
        patch("clippertv.ingest.clipper.download_csv", fake.download),
        patch("clippertv.data.db.get_database", lambda: db),
        patch.object(logs, "_emit", lambda *_a, **_k: None),
    ):
        for n in range(STORM_DAYS + CALM_DAYS):
            clock.now = start + timedelta(days=n)
            if n == STORM_DAYS:
                fake.storm, fake.dead_window = False, None
            for email, day in joins.items():
                if day == n:
                    user = store.create_user(email)
                    store.set_clipper_credentials(user.id, email, "pw")
                    # As soon as they connect, in the evening: UTC's tomorrow.
                    clock.now = start + timedelta(days=n, hours=-8)
                    service.run_ingestion(days=7, user_id=user.id, whole_gap=True)
                    clock.now = max(clock.now, start + timedelta(days=n))
            if down[0] <= clock.now.date() <= down[1]:
                continue
            weekly = clock.now.weekday() == 0
            before, began = fake.requests, clock.now
            calls = 0

            real = service.record_answers

            def killed(*args, _day=n, _real=real):
                nonlocal calls
                calls += 1
                if _day in crash_on and calls == 4:
                    raise KeyboardInterrupt
                return _real(*args)

            try:
                with patch(f"{name}.record_answers", killed):
                    service.run_ingestion(
                        days=65 if weekly else 7, retry_flagged=weekly, pause=20
                    )
            except KeyboardInterrupt:
                pass
            longest = max(longest, (clock.now - began).total_seconds())
            if not weekly:
                quiet.append(fake.requests - before)

    stored = [r[0] for r in db.execute("SELECT trip_id FROM raw_csv").fetchall()]
    linked = {c for a in accounts.values() for c in a.cards}
    # The last fortnight's rides may still be on their way.
    due = [
        r
        for r in rides
        if r.card in linked and r.posted < clock.now - timedelta(days=14)
    ]
    have = set(stored)
    return Report(
        seed,
        [r for r in due if r.trip_id not in have],
        sorted(have - {r.trip_id for r in rides}),
        min(quiet[-10:]),
        len(accounts),
        longest,
    )


def main() -> int:
    count = int(sys.argv[1]) if len(sys.argv) > 1 else 50
    first = int(sys.argv[2]) if len(sys.argv) > 2 else 0
    bad = 0
    for seed in range(first, first + count):
        report = simulate(seed)
        if not report.ok:
            bad += 1
            days = sorted({r.at.date().isoformat() for r in report.missing})
            print(
                f"seed {seed}: {len(report.missing)} rides missing"
                f" ({', '.join(days[:1] + days[-1:])}), ending on"
                f" {report.quiet_requests} requests a day for {report.riders} riders,"
                f" longest run {report.longest_run / 60:.0f} min"
            )
    print(f"{count - bad} of {count} simulations had every ride")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
