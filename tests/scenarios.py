"""Made-up riders for the situations the dashboard has to get right.

Add one here whenever a question starts with "what about someone who...".
``tests/web/test_scenarios.py`` loads the dashboard as each of them on every
test run. To look at them:

    uv run --with playwright python -m tests.scenarios            # all
    uv run --with playwright python -m tests.scenarios january    # by name
    uv run python -m tests.scenarios --list
    uv run python -m tests.scenarios --serve january    # click around yourself

Pictures go to ``tmp/scenarios/``: the top of the page in each view of its
switch, on a phone by default (``--width 340`` for a small one, ``--width 1280``
for a desktop, ``--dark`` for night, ``--full`` for the whole page). It says so
when something runs off the edge. Set ``CHROMIUM`` to use a browser Playwright
didn't install itself.

Everyone here is invented. Never paste in a real rider's rides: the repo is
public.
"""

from __future__ import annotations

import argparse
import contextlib
import logging
import os
import random
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import libsql

from clippertv.auth.crypto import CredentialEncryption
from clippertv.config import LOCAL_TZ
from clippertv.data.db import Database
from clippertv.data.migrate import migrate
from clippertv.data.models import User
from clippertv.data.queries import QueryLayer
from clippertv.data.user_store import UserStore
from clippertv.derive.rebuild import rebuild
from clippertv.ingest.bankcard import BankRide, store_bank_rides
from clippertv.web import auth as web_auth
from clippertv.web import rides as rides_page
from clippertv.web import routes, settings_routes
from clippertv.web.cf_access import AccessVerifier
from clippertv.web.deps import get_db, get_queries, get_user_store
from clippertv.web.main import app

HAIGHT, MASONIC = "Haight/Noriega", "Masonic"
MUNI_PASS = "Muni-Only Pass (Adult)"


class World:
    """An empty database, and shorthand for putting riders in it."""

    def __init__(self, today: date) -> None:
        self.today = today
        self.conn = libsql.connect(":memory:")
        migrate(self.conn)
        self.store = UserStore(
            client=self.conn,
            crypto=CredentialEncryption(CredentialEncryption.generate_key()),
        )
        self._trips = 0

    def rider(
        self, name: str = "Robin", *, fetched: date | None = None, imported: bool = True
    ) -> User:
        """Someone with Clipper connected, fetched this morning by default."""
        user = self.store.create_user(f"{name.split()[0].lower()}@example.com")
        self.store.update_user_name(user.id, name)
        self.store.set_clipper_credentials(user.id, "c@example.com", "pw")
        self.store.discover_and_sync_cards(user.id, [f"card-{user.id}"])
        if imported:
            day = fetched or self.today
            at = datetime(day.year, day.month, day.day, 13, 1, tzinfo=UTC)
            self.store.record_fetch_success(user.id, at)
        return user

    def ride(
        self,
        user: User,
        day: date,
        op: str = "Muni",
        start: str | None = HAIGHT,
        end: str | None = None,
        fare: float = 2.85,
        *,
        at: str = "08:00",
        on_pass: str | None = None,
    ) -> None:
        self._trips += 1
        self.conn.execute(
            "INSERT INTO raw_csv (trip_id, account_number, start_datetime,"
            " start_location, end_location, fare, operator, pass_type)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [
                f"t{self._trips}",
                f"card-{user.id}",
                f"{day}T{at}:00",
                start,
                end,
                fare,
                op,
                on_pass,
            ],
        )

    def rides(self, user: User, first: date, last: date, every: int = 3, **ride):
        """A ride every few days."""
        for n in range(0, (last - first).days + 1, every):
            self.ride(user, first + timedelta(days=n), **ride)

    def bike(self, user: User, *days: date) -> None:
        """Lyft Bike rides from the rider's Lyft download, so no prices."""
        from clippertv.ingest.lyft_bike import store_download

        rows = [
            {
                "reserved_at": "",
                "cancelled_at": "",
                "unlocked_at": f"{day} 18:00:00 UTC",
                "dropped_off_at": f"{day} 18:12:00 UTC",
                "start_lat": "37.776619",
                "start_lng": "-122.417385",
                "destination_lat": "37.770519",
                "destination_lng": "-122.442326",
                "distance_travelled_meters": "",
            }
            for day in days
        ]
        store_download(Database(lambda: self.conn), user.id, rows)

    def bike_from_history(self, user: User, day: date) -> None:
        """A Lyft Bike ride known only from the history page, so with no stops."""
        from clippertv.ingest.lyft_bike import store_history

        row = {
            "day": f"{day:%B} {day.day}, {day.year}",
            "start_time": "1:21 PM",
            "duration": "6 min",
            "price": "$1.11",
            "bike": "111-2222",
        }
        store_history(Database(lambda: self.conn), user.id, [row])

    def bank(self, user: User, uploaded: date, *days: date, name: str = "Visa") -> None:
        card = self.store.create_bank_card(user.id, name)
        rides = [
            BankRide(
                trip_id=f"{name}{n}",
                start_datetime=datetime(day.year, day.month, day.day, 9),
                end_datetime=None,
                fare=2.85,
                operator="Muni",
            )
            for n, day in enumerate(days)
        ]
        db = Database(lambda: self.conn)
        store_bank_rides(db, user.id, card.account_number, rides)
        at = datetime(uploaded.year, uploaded.month, uploaded.day, 20, tzinfo=UTC)
        self.store.mark_uploaded(card.id, at)

    def race(self, user: User, *friends: User) -> None:
        for friend in friends:
            self.store.invite_to_compare(user, friend.email)
            [invite] = self.store.get_incoming_invites(friend)
            self.store.accept_invite(friend, invite.share.id)


DEC_27 = date(2026, 12, 27)


@dataclass(frozen=True)
class Scenario:
    name: str
    about: str
    seed: Callable[[World], User]
    today: date = DEC_27
    # Bay Area hour and minute the page is opened.
    at: tuple[int, int] = (12, 0)
    # The switch's choices; none for a page without one.
    views: tuple[str, ...] = ("December", "2026", "All time")
    # Text at the top of the page (the totals and the boxes under them).
    shows: tuple[str, ...] = ()
    hides: tuple[str, ...] = ()
    # Text anywhere on the page, for riders with no totals yet.
    page: tuple[str, ...] = field(default=())


SCENARIOS: list[Scenario] = []


def scenario(name: str, about: str, **expected):
    def add(seed: Callable[[World], User]) -> Callable[[World], User]:
        SCENARIOS.append(Scenario(name, about, seed, **expected))
        return seed

    return add


# --- What they ride ---


def _regular(w: World, name: str = "Robin", since: date = date(2024, 9, 3)) -> User:
    """Two years of buses and BART with transfers."""
    user = w.rider(name)
    yesterday = w.today - timedelta(days=1)
    w.rides(user, since, yesterday, 3)
    bart = {"op": "BART", "start": "Fruitvale", "end": "Embarcadero (BART)"}
    w.rides(user, since, yesterday, 9, fare=4.4, at="17:00", **bart)
    w.rides(user, since, w.today - timedelta(days=20), 11, start="N", at="12:00")
    w.rides(user, since, yesterday, 9, start=MASONIC, fare=0.0, at="08:40")
    return user


@scenario(
    "regular",
    "Two years on Clipper, no Lyft Bike",
    shows=("Most ridden", "Streak", "Transfer savings", "vs. Nov", "vs. 2025"),
    hides=("Lyft Bike", "saved on transfers"),
)
def _(w: World) -> User:
    return _regular(w)


@scenario(
    "bike-this-month",
    "Rode Lyft Bike this month: it takes the transfer savings box",
    shows=("Lyft Bike", "saved on transfers"),
    hides=("Transfer savings",),
)
def _(w: World) -> User:
    user = _regular(w)
    w.bike(user, date(2026, 5, 2), date(2026, 12, 3), date(2026, 12, 9))
    return user


@scenario(
    "rides-without-stops",
    "Latest rides have no stops or line: each row says so",
    shows=("Lyft Bike",),
    page=("$1.11", "Unknown route", "Unknown line"),
)
def _(w: World) -> User:
    user = _regular(w)
    w.bike_from_history(user, date(2026, 12, 26))
    w.ride(user, date(2026, 12, 26), "Marin Transit", None, at="15:00")
    w.ride(user, date(2026, 12, 26), "SF Bay Ferry", None, at="17:30")
    return user


@scenario(
    "bike-last-month",
    "Rode Lyft Bike last month, not yet this month",
    shows=("Lyft Bike", "0 rides", "2 in November"),
    hides=("Transfer savings",),
)
def _(w: World) -> User:
    user = _regular(w)
    w.bike(user, date(2026, 11, 3), date(2026, 11, 9))
    return user


@scenario(
    "bike-long-ago",
    "Hasn't been on a Lyft Bike since summer: back to transfer savings",
    shows=("Transfer savings",),
)
def _(w: World) -> User:
    user = _regular(w)
    w.bike(user, date(2026, 7, 3), date(2026, 7, 9))
    return user


@scenario(
    "bike-only",
    "Lyft Bike and nothing else, so bikes are the totals",
    shows=("Most ridden", "4 rides"),
    hides=("Transfer savings",),
)
def _(w: World) -> User:
    user = w.store.create_user("robin@example.com")
    w.store.update_user_name(user.id, "Robin")
    days = [date(2025, 6, 1), date(2026, 3, 1), date(2026, 11, 4), date(2026, 12, 5)]
    w.bike(user, *days)
    return user


@scenario(
    "no-transfers",
    "Never saved on a transfer: no third box",
    shows=("Most ridden", "Streak"),
    hides=("Transfer savings", "Lyft Bike"),
)
def _(w: World) -> User:
    user = w.rider()
    w.rides(user, date(2025, 1, 2), date(2026, 12, 26), 4)
    return user


@scenario(
    "now-and-then",
    "A few rides a year: no streak, no savings",
    shows=("Most ridden",),
    hides=("Streak", "streak", "Transfer savings"),
)
def _(w: World) -> User:
    user = w.rider()
    for day in ("2024-05-01", "2025-08-09", "2026-02-14", "2026-10-03", "2026-12-12"):
        w.ride(user, date.fromisoformat(day))
    return user


@scenario(
    "trains-and-ferries",
    "Long station names in the top route",
    shows=("South San Francisco",),
)
def _(w: World) -> User:
    user = w.rider()
    sfo = "SFO Airport"
    for month in range(1, 13):
        w.ride(user, date(2026, month, 5), "BART", "South San Francisco", sfo, 5.0)
        w.ride(user, date(2026, month, 6), "BART", "South San Francisco", sfo, 5.0)
        w.ride(user, date(2026, month, 9), "Caltrain", "Palo Alto", "4th and King", 7)
        w.ride(
            user, date(2026, month, 12), "SF Bay Ferry", "Harbor Bay", None, fare=5.2
        )
    w.ride(user, date(2025, 3, 1), "SMART", "San Rafael", "Larkspur", 1.5)
    return user


@scenario(
    "monthly-pass",
    "Rides free on a pass: spend is the pass, and transfers save nothing",
    shows=("$86",),
    hides=("Transfer savings",),
)
def _(w: World) -> User:
    user = w.rider()
    w.rides(user, date(2025, 8, 1), date(2026, 12, 26), 2, fare=0.0, on_pass=MUNI_PASS)
    return user


@scenario(
    "big-numbers",
    "Thousands of rides and dollars, a long name and long-named friends",
    shows=("behind Bartholomew",),
)
def _(w: World) -> User:
    user = w.rider("Maximiliana Rodriguez")
    bus = {"op": "AC Transit", "start": "51B", "fare": 6.0}
    for at in ("07:00", "10:00", "13:00", "16:00", "19:00"):
        w.rides(user, date(2024, 1, 1), date(2026, 12, 26), 1, at=at, **bus)
    friend = w.rider("Bartholomew")
    for at in ("06:00", "08:00", "11:00", "14:00", "17:00", "20:00", "22:30"):
        w.rides(friend, date(2024, 1, 1), date(2026, 12, 26), 1, at=at)
    w.race(user, friend)
    return user


@scenario(
    "many-systems",
    "Eleven systems on two cards, and no name, just a long email address",
    shows=("rides",),
)
def _(w: World) -> User:
    user = w.rider("a.very.long.email.address.for.testing")
    w.store.update_user_name(user.id, "")
    w.store.discover_and_sync_cards(user.id, [f"card-{user.id}", "card-second"])
    places = {
        "BART": ("Fruitvale", "Embarcadero (BART)"),
        "Caltrain": ("Palo Alto", "4th and King"),
        "SF Bay Ferry": ("Harbor Bay", "SF Ferry Building"),
        "SMART": ("San Rafael", "Larkspur"),
    }
    buses = {"AC Transit": "51B", "SamTrans": "292", "VTA": "22", "WestCAT": "JX"}
    buses |= {"Golden Gate Transit": "101", "Marin Transit": "17", "Muni": HAIGHT}
    first, last = date(2025, 1, 3), date(2026, 12, 26)
    for n, (op, (start, end)) in enumerate(places.items()):
        w.rides(user, first, last, 5 + n, op=op, start=start, end=end, at="07:30")
    for n, (op, line) in enumerate(buses.items()):
        w.rides(user, first, last, 6 + 3 * n, op=op, start=line, at=f"{9 + n:02d}:00")
    return user


@scenario("all-hidden", "Every card hidden", views=(), page=("Your card is hidden",))
def _(w: World) -> User:
    user = _regular(w)
    for card in w.store.get_user_clipper_cards(user.id):
        w.store.set_card_hidden(card.id, True)
    return user


# --- When they look ---


@scenario(
    "january",
    "Mid-January: the year offered is the one that just ended",
    today=date(2027, 1, 15),
    views=("January", "2026", "All time"),
    shows=("vs. Dec", "vs. 2025"),
)
def _(w: World) -> User:
    return _regular(w)


@scenario(
    "january-2nd",
    "January 2, before the first ride of the year: still December",
    today=date(2027, 1, 2),
    views=("December", "2026", "All time"),
    hides=("so far",),
)
def _(w: World) -> User:
    user = w.rider()
    w.rides(user, date(2025, 1, 1), date(2026, 12, 29), 3)
    return user


@scenario(
    "first-of-the-month",
    "One ride into a new month",
    today=date(2026, 12, 2),
    shows=("1 ride so far", "Same as Nov pace"),
)
def _(w: World) -> User:
    user = w.rider()
    w.rides(user, date(2025, 1, 1), date(2026, 11, 28), 3)
    w.ride(user, date(2026, 12, 1))
    return user


@scenario(
    "leap-day",
    "February 29, which last year didn't have",
    today=date(2028, 3, 1),
    views=("February", "2028", "All time"),
)
def _(w: World) -> User:
    user = w.rider()
    w.rides(user, date(2026, 12, 1), date(2028, 2, 27), 3)
    w.ride(user, date(2028, 2, 29))
    return user


@scenario(
    "stopped-riding",
    "Last ride in August, still fetched daily",
    views=("August", "2026", "All time"),
    shows=("43 vs. 2025",),  # up to yesterday, not up to August
    hides=("so far this", "$0 spent"),
)
def _(w: World) -> User:
    user = w.rider()
    w.rides(user, date(2025, 1, 1), date(2026, 8, 20), 3)
    return user


@scenario(
    "stopped-last-year",
    "Nothing at all this year",
    views=("October", "2025"),
)
def _(w: World) -> User:
    user = w.rider()
    w.rides(user, date(2025, 2, 1), date(2025, 10, 20), 3)
    return user


@scenario(
    "back-after-a-break",
    "Rode in 2024, then not until this month: no full month to chart",
    shows=("12 vs. 2025",),
)
def _(w: World) -> User:
    user = w.rider()
    w.rides(user, date(2024, 1, 2), date(2024, 5, 20), 2)
    w.rides(user, date(2026, 12, 3), date(2026, 12, 26), 2)
    return user


# --- How long they've been here, and where the rides come from ---


@scenario(
    "first-month",
    "Only this month: nothing to compare with, and no switch",
    views=(),
    hides=("vs.", "Same as"),
    page=("December 2026",),
)
def _(w: World) -> User:
    user = w.rider()
    w.rides(user, date(2026, 12, 10), date(2026, 12, 26), 2)
    return user


@scenario(
    "first-year",
    "Started in September: all time would only repeat the year",
    views=("December", "2026"),
    hides=("vs. 2025",),
)
def _(w: World) -> User:
    return _regular(w, since=date(2026, 9, 3))


@scenario(
    "mid-last-year",
    "Started partway through last year: the years don't compare",
    hides=("vs. 2025",),
)
def _(w: World) -> User:
    return _regular(w, since=date(2025, 7, 1))


@scenario(
    "bank-card-only",
    "Taps a bank card and uploads its history by hand",
    shows=("rides",),
)
def _(w: World) -> User:
    user = w.store.create_user("robin@example.com")
    w.store.update_user_name(user.id, "Robin")
    days = [date(2025, 1, 5) + timedelta(days=5 * n) for n in range(143)]
    w.bank(user, date(2026, 12, 20), *(d for d in days if d <= date(2026, 12, 19)))
    return user


@scenario(
    "stale-bank-card",
    "Clipper is current, the bank card was last uploaded in October",
)
def _(w: World) -> User:
    user = _regular(w)
    days = [date(2025, 1, 5) + timedelta(days=10 * n) for n in range(65)]
    w.bank(user, date(2026, 10, 15), *(d for d in days if d <= date(2026, 10, 14)))
    return user


@scenario(
    "bank-cards-due",
    "Two bank cards to upload, now that December is over",
    today=date(2027, 1, 1),
    views=("December", "2026", "All time"),
    page=(
        "Upload your December bank card rides for Visa and Phone!",
        "I didn’t ride with Visa in December",
    ),
)
def _(w: World) -> User:
    user = _regular(w)
    for name in ("Visa", "Phone"):
        w.bank(user, date(2026, 12, 2), date(2026, 11, 20), name=name)
    return user


@scenario(
    "importing",
    "First import under way: December and November are in",
    views=("December", "2026"),
    hides=("vs. 2025", "behind", "ahead"),
    page=("Older rides are rolling in",),
)
def _(w: World) -> User:
    user = w.rider(imported=False)
    w.rides(user, date(2026, 11, 10), date(2026, 12, 26), 2)
    return user


@scenario(
    "password-refused",
    "Clipper turned the password away; the old rides still show",
)
def _(w: World) -> User:
    user = _regular(w)
    w.store.set_needs_reauth(user.id, True)
    return user


@scenario(
    "clipper-sent-nothing",
    "First import just finished with nothing: we keep asking",
    views=(),
    page=("Clipper hasn't sent any rides yet",),
)
def _(w: World) -> User:
    user = w.store.create_user("robin@example.com")
    w.store.update_user_name(user.id, "Robin")
    w.store.set_clipper_credentials(user.id, "c@example.com", "pw")
    w.store.record_fetch_success(user.id, datetime.now(UTC))
    return user


@scenario(
    "no-card-at-clipper",
    "First import just finished: the Clipper account has no card",
    views=(),
    page=("There's no card in your Clipper account",),
)
def _(w: World) -> User:
    user = w.rider()
    w.conn.execute("DELETE FROM clipper_cards")
    w.store.sync_listed_cards(user.id, [])
    return user


@scenario(
    "people-you-may-know",
    "A friend's friends to pick from: one picked them, one hides their name",
    page=(
        "Rosa Wants to race you",
        "Theo Maya's friend",
        "You'll see 1 more once they let people find them",
    ),
)
def _(w: World) -> User:
    user, maya = _regular(w), _regular(w, "Maya")
    theo, rosa, owen = w.rider("Theo"), w.rider("Rosa"), w.rider("Owen")
    w.race(maya, user, theo, rosa, owen)
    for person in (user, theo, rosa):
        w.store.set_name_shown(person.id, True)
    now = {u.id: u for u in map(w.store.get_user_by_id, (user.id, rosa.id)) if u}
    w.store.pick(now[rosa.id], user.id)
    return now[user.id]


@scenario(
    "first-to-show-their-name",
    "Said yes to seeing friends' friends before any of them did",
    page=("2 friends of friends are on ClipperTV. You'll see them here",),
)
def _(w: World) -> User:
    user, maya = _regular(w), _regular(w, "Maya")
    w.race(maya, user, w.rider("Theo"), w.rider("Rosa"))
    w.store.set_name_shown(user.id, True)
    found = w.store.get_user_by_id(user.id)
    assert found is not None
    return found


@scenario(
    "asked-about-friends-friends",
    "Hasn't been asked yet whether friends' friends can see their name",
    page=("1 friend of a friend is on ClipperTV",),
)
def _(w: World) -> User:
    user, maya = _regular(w), _regular(w, "Maya")
    w.race(maya, user, w.rider("Theo"))
    return user


@scenario("nobody-yet", "Signed in, nothing connected", views=(), page=("Clipper",))
def _(w: World) -> User:
    return w.store.create_user("robin@example.com")


@scenario("no-rides", "Connected, but the card has no rides", views=())
def _(w: World) -> User:
    return w.rider()


# --- Who they race ---


@scenario(
    "tied",
    "Level with a friend",
    shows=("tied with Maya",),
)
def _(w: World) -> User:
    user, maya = w.rider("Robin"), w.rider("Maya")
    for rider in (user, maya):
        w.rides(rider, date(2025, 1, 1), date(2026, 12, 26), 3)
    w.race(user, maya)
    return user


@scenario(
    "winning",
    "First of three",
    shows=("1st", "ahead of", "months won"),
    page=("Months won: you",),
)
def _(w: World) -> User:
    user = _regular(w)
    maya, theo = w.rider("Maya"), w.rider("Theo")
    w.rides(maya, date(2025, 1, 1), date(2026, 12, 26), 4)
    w.rides(theo, date(2025, 1, 1), date(2026, 12, 26), 7)
    w.race(user, maya, theo)
    return user


@scenario(
    "race-settling",
    "The month's first days: the race line keeps last month's result",
    today=date(2026, 12, 2),
    shows=("in November",),
)
def _(w: World) -> User:
    user = _regular(w)
    maya = w.rider("Maya")
    w.rides(maya, date(2025, 1, 1), date(2026, 12, 1), 4)
    w.race(user, maya)
    return user


@scenario(
    "friend-without-rides",
    "The only friend has nothing to count yet",
    hides=("behind", "ahead", "Race your friends"),
)
def _(w: World) -> User:
    user = _regular(w)
    w.race(user, w.rider("Maya", imported=False))
    return user


@scenario(
    "never-first",
    "Always behind: all time shows their best finish",
    shows=("Best:",),
)
def _(w: World) -> User:
    user = _regular(w)
    maya, theo = w.rider("Maya"), w.rider("Theo")
    w.rides(maya, date(2024, 9, 3), date(2026, 12, 26), 1)
    w.rides(theo, date(2025, 9, 1), date(2026, 12, 26), 1)
    w.race(user, maya, theo)
    return user


@scenario(
    "many-friends",
    "Ten friends: the Race chart lights up the top three and fades the rest",
    shows=("7th", "behind"),
)
def _(w: World) -> User:
    user = _regular(w)
    names = ["Maya", "Theo", "Priya", "Owen", "Lucia"]
    names += ["Desmond", "Hana", "Felix", "Imani", "Jonah"]
    friends = [w.rider(name) for name in names]
    luck = random.Random(1)  # the same every time
    for n, friend in enumerate(friends):
        rate = 0.3 + n * 0.08
        for day in range((date(2026, 12, 26) - date(2025, 1, 1)).days + 1):
            if day % 30 == 0:
                busy = rate * luck.uniform(0.6, 1.4)
            if luck.random() < busy:
                w.ride(friend, date(2025, 1, 1) + timedelta(days=day))
    w.race(user, *friends)
    return user


# --- Loading one ---


@contextlib.contextmanager
def world(which: Scenario) -> Iterator[User]:
    """Point the app at this rider's database, on the scenario's day."""

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            day = which.today
            opened = datetime(day.year, day.month, day.day, *which.at, tzinfo=LOCAL_TZ)
            return opened.astimezone(tz) if tz else opened.replace(tzinfo=None)

    made = World(which.today)
    user = which.seed(made)
    made.conn.commit()
    rebuild(Database(lambda: made.conn))
    config = {"CF_ACCESS_TEAM_DOMAIN": "t.example", "CF_ACCESS_AUD": "aud"}
    app.dependency_overrides[get_user_store] = lambda: made.store
    app.dependency_overrides[get_db] = lambda: Database(lambda: made.conn)
    app.dependency_overrides[get_queries] = lambda: QueryLayer(made.conn)
    try:
        with (
            patch.multiple(web_auth.EnvConfig, **config),
            patch.object(AccessVerifier, "email_from_token", lambda _self, t: t),
            patch.object(routes, "datetime", Clock),
            patch.object(rides_page, "datetime", Clock),
            patch.object(settings_routes, "datetime", Clock),
        ):
            yield user
    finally:
        app.dependency_overrides.clear()


# --- Looking at them ---

PORT = 8765
OUT = Path("tmp/scenarios")
# Text at the top of the page that a narrow screen cuts off, in any view.
SPILLS = """() => [...document.querySelectorAll('.top-totals *, .station-ledger *')]
    .filter(e => !e.children.length
        && e.getBoundingClientRect().right > document.documentElement.clientWidth)
    .map(e => e.textContent.trim()).join(', ')"""


def _serve() -> None:
    import uvicorn

    logging.disable()  # a line per request, otherwise

    server = uvicorn.Server(uvicorn.Config(app, port=PORT, log_level="error"))
    threading.Thread(target=server.run, daemon=True).start()
    while not server.started:
        time.sleep(0.05)


def _shoot(chosen: list[Scenario], width: int, dark: bool, full: bool) -> None:
    from playwright.sync_api import sync_playwright

    from clippertv.web.cf_access import HEADER_NAME

    OUT.mkdir(parents=True, exist_ok=True)
    phone = width < 700
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=os.environ.get("CHROMIUM"))
        for which in chosen:
            with world(which) as user:
                page = browser.new_page(
                    viewport={"width": width, "height": 844},
                    device_scale_factor=2,
                    is_mobile=phone,
                    has_touch=phone,
                    color_scheme="dark" if dark else "light",
                    reduced_motion="reduce",
                    extra_http_headers={HEADER_NAME: user.email},
                )
                page.goto(f"http://localhost:{PORT}/")
                page.evaluate("document.fonts.ready")
                for view in page.locator("[data-show-view]").all() or [None]:
                    if view:
                        view.click()
                    key = view.get_attribute("data-show-view") if view else "page"
                    target = OUT / f"{which.name}-{key}-{width}.png"
                    box = page.locator(".station-ledger")
                    if full or not box.count():
                        page.screenshot(path=target, full_page=True)
                        continue
                    ends = "e => e.getBoundingClientRect().bottom + scrollY + 24"
                    top = page.locator(".eyebrow").first.evaluate(
                        "e => e.getBoundingClientRect().top + scrollY - 12"
                    )
                    top = top if phone else 0
                    clip = {"x": 0, "y": top, "width": width}
                    clip["height"] = box.evaluate(ends) - top
                    page.screenshot(path=target, full_page=True, clip=clip)
                spills = page.evaluate(SPILLS)
                page.close()
                print(which.name, f"  RUNS OFF THE EDGE: {spills}" if spills else "")
        browser.close()
    print(f"Wrote {OUT}/")


def main() -> None:
    parser = argparse.ArgumentParser(description="Look at the made-up riders.")
    parser.add_argument("names", nargs="*", help="which ones (default: all)")
    parser.add_argument("--list", action="store_true", help="say what there is")
    parser.add_argument("--serve", action="store_true", help="leave one running")
    parser.add_argument("--width", type=int, default=390)
    parser.add_argument("--dark", action="store_true")
    parser.add_argument("--full", action="store_true", help="the whole page")
    args = parser.parse_args()
    known = {s.name: s for s in SCENARIOS}
    if args.list:
        for s in SCENARIOS:
            print(f"{s.name:<22}{s.about}")
        return
    if missing := [n for n in args.names if n not in known]:
        parser.error(f"no such scenario: {', '.join(missing)}")
    chosen = [known[n] for n in args.names] or SCENARIOS
    if args.serve:
        if len(args.names) != 1:
            parser.error("--serve takes one scenario")
        with (
            world(chosen[0]) as user,
            patch.object(
                web_auth.AccessIdentity, "email_for", lambda _self, _request: user.email
            ),
        ):
            _serve()
            print(f"http://localhost:{PORT}/  (Ctrl-C to stop)")
            with contextlib.suppress(KeyboardInterrupt):
                threading.Event().wait()
        return
    _serve()
    _shoot(chosen, args.width, args.dark, args.full)


if __name__ == "__main__":
    main()
