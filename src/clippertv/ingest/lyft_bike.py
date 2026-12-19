"""Lyft Bike (formerly Bay Wheels) receipt emails.

Lyft Bike has no API for a rider's own history, but it emails a receipt for
every ride and for each membership renewal. Those emails are stored as
delivered in ``raw_lyft_email`` (``store_emails``), and the rebuild reads
them with ``parse_ride`` and ``parse_renewal``.

A ride receipt, once its markup is stripped, reads like this::

    DECEMBER 16, 2026 AT 6:03 PM Thanks for riding with us! 774-4675
    Free unlock $0.00 Ebike ride ($0.17 per min for 18 min) $3.06
    SF Sales Tax $0.26 Apple Pay (MasterCard) Next billing date: 12/20/2026
    $3.32 Member savings Saved this trip $7.35 Your Trip
    Lombard St at Columbus Ave Start 6:03 pm Lincoln Blvd at Hoffman St
    End 6:20 pm Question about charges? Receipt # 2298533350674826178

The charge lines vary: an unlock fee, a reservation, an out-of-station
parking fee, a per-ride cap ("up to $2.00") and Lyft Pass credits that bring
the total to $0.00 all occur. Times are local (Pacific).

    uv run clippertv-lyft-import --email you@example.com receipts.mbox
"""

from __future__ import annotations

import argparse
import email
import email.policy
import logging
import mailbox
import re
import sys
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from email.utils import parseaddr, parsedate_to_datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup

from clippertv.data.db import Database, insert_rows

log = logging.getLogger(__name__)

PACIFIC = ZoneInfo("America/Los_Angeles")
SENDER_DOMAINS = ("lyftbikes.com", "baywheels.com")

_MONEY = r"-?\$\d[\d,]*\.\d\d"
_HEADER = re.compile(
    r"([A-Z]+ \d{1,2}, \d{4}) AT (\d{1,2}:\d{2} [AP]M) Thanks for riding with us!"
    r" (\S+) (.*?) (?:Member [Ss]avings|Your Trip)"
)
_ITEM = re.compile(rf"(.+?) ({_MONEY})(?= |$)")
_TRIP = re.compile(
    r"Your Trip (.+?) Start (\d{1,2}:\d{2} [ap]m) (.+?) End (\d{1,2}:\d{2} [ap]m)"
)
_RECEIPT = re.compile(r"Receipt # (\d+)")
_RIDE_LINE = re.compile(r"^(.*?)\s*ride\b", re.I)
_MINUTES = re.compile(r"for (\d+) min")
_SAVED = re.compile(rf"Saved this trip ({_MONEY})")
_CREDITS = ("Lyft Pass", "Credit", "Promo", "Discount")


def money(text: str) -> float:
    s = text.replace("$", "").replace(",", "")
    return float(s)


def _clean(text: str) -> str:
    """Collapse whitespace, including the zero-width padding Lyft adds."""
    text = text.replace("\u200c", " ").replace("\u00a0", " ").replace("\u200b", " ")
    return re.sub(r"\s+", " ", text).strip()


def html_to_text(html: str) -> str:
    return _clean(BeautifulSoup(html, "html.parser").get_text(" "))


# --- Parsed receipts ---


@dataclass(frozen=True)
class LyftRide:
    receipt: str
    start: datetime  # local, naive
    end: datetime | None
    bike: str  # the bike's number
    bike_type: str  # "Ebike", "Classic bike", ...
    minutes: int | None
    start_location: str | None
    end_location: str | None
    charges: tuple[tuple[str, float], ...]  # every line before credits
    credits: float  # Lyft Pass and the like, as a positive number
    total: float  # what the card was charged
    saved: float | None  # "Member savings"

    @property
    def cost(self) -> float:
        """What the ride cost before credits: fees, ride time and tax."""
        return round(sum(amount for _, amount in self.charges), 2)


@dataclass(frozen=True)
class LyftRenewal:
    ts: datetime  # local, naive
    product: str
    total: float
    valid_through: str


def _clock(day: datetime, text: str) -> datetime:
    t = datetime.strptime(text.upper(), "%I:%M %p")
    return day.replace(hour=t.hour, minute=t.minute)


def parse_ride(body: str) -> LyftRide | None:
    """A ride receipt's fields, or None if the text is not one."""
    text = _clean(body)
    head = _HEADER.search(text)
    receipt = _RECEIPT.search(text)
    if head is None or receipt is None:
        return None
    start = datetime.strptime(f"{head[1]} {head[2]}", "%B %d, %Y %I:%M %p")

    items = [(label.strip(), money(amount)) for label, amount in _ITEM.findall(head[4])]
    if not items:
        return None
    *lines, (_payment, total) = items  # the last line is the card and total
    charges = tuple((label, a) for label, a in lines if not label.startswith(_CREDITS))
    credits = -sum((a for label, a in lines if label.startswith(_CREDITS)), 0.0)

    ride_line = next((label for label, _ in charges if _RIDE_LINE.match(label)), "")
    kind = _RIDE_LINE.match(ride_line)
    minutes = _MINUTES.search(ride_line)

    trip = _TRIP.search(text)
    end = None
    if trip:
        end = _clock(start, trip[4])
        if end < start:  # past midnight
            end += timedelta(days=1)
    saved = _SAVED.search(text)
    if minutes is None and end is not None:  # a capped ride prints no minutes
        minutes_n: int | None = int((end - start).total_seconds() // 60)
    else:
        minutes_n = int(minutes[1]) if minutes else None
    return LyftRide(
        receipt=receipt[1],
        start=start,
        end=end,
        bike=head[3],
        bike_type=kind[1].strip() if kind else "",
        minutes=minutes_n,
        start_location=trip[1] if trip else None,
        end_location=trip[3] if trip else None,
        charges=charges,
        credits=round(credits, 2),
        total=total,
        saved=money(saved[1]) if saved else None,
    )


_RENEWAL = re.compile(
    rf"valid through ([A-Z][a-z]+ \d{{1,2}}, \d{{4}}).*?"
    rf"Subscription Type: (.+?) Subtotal.*?TOTAL ({_MONEY})",
)


def parse_renewal(body: str, received_at: datetime) -> LyftRenewal | None:
    """A membership purchase or renewal receipt, dated when it was sent."""
    m = _RENEWAL.search(_clean(body))
    if m is None:
        return None
    local = received_at.astimezone(PACIFIC).replace(tzinfo=None)
    return LyftRenewal(local, m[2].strip(), money(m[3]), m[1])


# --- Storing emails ---


@dataclass(frozen=True)
class LyftEmail:
    message_id: str
    received_at: datetime  # aware
    sender: str
    subject: str
    body: str


def is_lyft_bike(sender: str) -> bool:
    address = parseaddr(sender)[1].lower()
    return any(address.endswith(f"@updates.{d}") for d in SENDER_DOMAINS)


def _body_text(msg: EmailMessage) -> str:
    html = msg.get_body(preferencelist=("html",))
    if html is not None:
        return html_to_text(html.get_content())
    plain = msg.get_body(preferencelist=("plain",))
    return _clean(plain.get_content()) if plain is not None else ""


def from_message(msg: EmailMessage) -> LyftEmail | None:
    """The receipt email inside msg, or None if it is not from Lyft Bike."""
    sender = str(msg.get("From", ""))
    if not is_lyft_bike(sender):
        return None
    date = msg.get("Date")
    message_id = str(msg.get("Message-ID", "")).strip()
    if not date or not message_id:
        return None
    received = parsedate_to_datetime(str(date))
    if received.tzinfo is None:
        received = received.replace(tzinfo=UTC)
    return LyftEmail(
        message_id, received, sender, str(msg.get("Subject", "")), _body_text(msg)
    )


def store_emails(db: Database, user_id: str, emails: Sequence[LyftEmail]) -> int:
    """Insert emails not stored yet; return how many were new."""
    latest = {e.message_id: e for e in emails}
    if not latest:
        return 0
    with db.transaction():
        before = db.execute(
            "SELECT COUNT(*) FROM raw_lyft_email WHERE user_id = ?", [user_id]
        ).fetchone()[0]
        insert_rows(
            db,
            "raw_lyft_email",
            ("message_id", "user_id", "received_at", "sender", "subject", "body"),
            [
                (
                    e.message_id,
                    user_id,
                    e.received_at.astimezone(UTC).isoformat(),
                    e.sender,
                    e.subject,
                    e.body,
                )
                for e in latest.values()
            ],
            verb="INSERT OR IGNORE",
        )
        after = db.execute(
            "SELECT COUNT(*) FROM raw_lyft_email WHERE user_id = ?", [user_id]
        ).fetchone()[0]
    return after - before


def read_files(paths: Iterable[Path]) -> list[LyftEmail]:
    """Lyft Bike emails in .eml files and mbox files (e.g. a Google Takeout)."""
    out: list[LyftEmail] = []
    policy = email.policy.default
    for path in paths:
        if path.suffix.lower() == ".eml":
            with path.open("rb") as f:
                messages = [email.message_from_binary_file(f, policy=policy)]
        else:
            box = mailbox.mbox(path, factory=None, create=False)
            messages = [
                email.message_from_bytes(box.get_bytes(key), policy=policy)
                for key in box.iterkeys()
            ]
        for msg in messages:
            found = from_message(msg)
            if found is not None:
                out.append(found)
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Store Lyft Bike receipt emails (.eml or mbox) for a user"
    )
    parser.add_argument("--email", required=True, help="the user's sign-in email")
    parser.add_argument("files", nargs="+", type=Path)
    parser.add_argument("--no-rebuild", action="store_true")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    from clippertv.data.db import get_database

    db = get_database()
    row = db.execute(
        "SELECT id FROM users WHERE email = ?", [args.email.strip().lower()]
    ).fetchone()
    if row is None:
        log.error("No user with email %s", args.email)
        return 1
    emails = read_files(args.files)
    new = store_emails(db, row[0], emails)
    log.info("Read %d Lyft Bike emails, %d new", len(emails), new)
    if new and not args.no_rebuild:
        from clippertv.derive.rebuild import rebuild

        rebuild(db)
    return 0


if __name__ == "__main__":
    sys.exit(main())
