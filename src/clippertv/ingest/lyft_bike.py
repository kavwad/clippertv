"""Lyft Bike (formerly Bay Wheels) rides: the data download and receipt emails.

Lyft Bike has no API for a rider's own history. Three sources fill the gap:

- The Lyft data download (account.lyft.com/privacy/data) has every ride back
  to the account's first in ``lyft_bike_scooters.csv``: unlock and drop-off
  times and coordinates, but no price or station name. ``read_download`` and
  ``store_download`` put its rows in ``raw_lyft_ride`` as delivered.
- Lyft emails a receipt for every paid ride and each membership renewal.
  Those are stored as delivered in ``raw_lyft_email`` (``store_emails``), and
  the rebuild reads them with ``parse_ride`` and ``parse_renewal``. They carry
  the cost and station names, and cover rides newer than the last download.
- account.lyftbikes.com/ride-history lists every Bay Area ride with its price,
  free ones too, but no places. It needs a texted code to sign in, so it's
  read by hand: the page's text, saved to a file ("Show More" pressed to the
  end), goes in ``raw_lyft_history`` (``store_history``).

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

    uv run clippertv-lyft-import --email you@example.com ~/Downloads/lyft_data
    uv run clippertv-lyft-import --email you@example.com receipts.mbox
    uv run clippertv-lyft-import --email you@example.com ride-history.txt
"""

from __future__ import annotations

import argparse
import csv
import email
import email.policy
import io
import mailbox
import re
import sys
import uuid
import zipfile
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from email.utils import parseaddr, parsedate_to_datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup

from clippertv import logs
from clippertv.data.db import Database, insert_rows
from clippertv.derive.build import bike_account

PACIFIC = ZoneInfo("America/Los_Angeles")
SENDER_DOMAINS = ("lyftbikes.com", "baywheels.com")
# Some ride receipts come from the address that also sends Lyft's car receipts,
# which we never keep: from here, only an email that reads as a bike ride.
SHARED_SENDER = "no-reply@lyftmail.com"

_MONEY = r"-?\$\d[\d,]*\.\d\d"
# A group ride's receipts (one per rider, all to whoever paid) say "Thanks for
# taking a Group ride with us!" and name the rider: "Ana's fare breakdown ...
# Ana's Trip ...".
_HEADER = re.compile(
    r"([A-Z]+ \d{1,2}, \d{4}) AT (\d{1,2}:\d{2} [AP]M)"
    r" Thanks for (?:riding|taking a Group ride) with us!"
    r" (\S+) (?:(\S+)['’]s fare breakdown )?(.*?)"
    r" (?:(?:Member|Lyft Pink) [Ss]avings|Members pay|This ride is free for members"
    r"|(?:Your|\S+['’]s) Trip)"
)
_ITEM = re.compile(rf"(.+?) ({_MONEY})(?= |$)")
_TRIP = re.compile(
    r"(?:Your|\S+['’]s) Trip (.+?) Start (\d{1,2}:\d{2} [ap]m)"
    r" (.+?) End (\d{1,2}:\d{2} [ap]m)"
)
_RECEIPT = re.compile(r"Receipt # (\d+)")
_RIDE_LINE = re.compile(r"^(.*?)\s*ride\b", re.I)
_MINUTES = re.compile(r"for (\d+) min")
_PER_MIN = re.compile(rf"\(({_MONEY}) per min")
_SAVED = re.compile(rf"Saved this trip ({_MONEY})")
_TAX = re.compile(r"^(.+?) Sales Tax$")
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
    per_minute: float | None = None  # the ride line's rate
    unlock: float = 0.0  # the unlock fee, if one was charged
    rider: str | None = None  # a group ride's rider, by first name

    @property
    def tax_place(self) -> str | None:
        """Whose sales tax was charged: "SF", "Oakland", "NYC"."""
        found = (_TAX.match(label) for label, _ in self.charges)
        return next((m[1] for m in found if m), None)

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
    """A ride receipt's fields, or None if the text is not one.

    Never raises: bodies are stored as received, so a mangled or made-up
    receipt (an impossible date) must not stop the rebuild for everyone. It
    is counted as unreadable instead.
    """
    try:
        return _parse_ride(body)
    except (ValueError, OverflowError):
        return None


def _parse_ride(body: str) -> LyftRide | None:
    text = _clean(body)
    head = _HEADER.search(text)
    receipt = _RECEIPT.search(text)
    if head is None or receipt is None:
        return None
    start = datetime.strptime(f"{head[1]} {head[2]}", "%B %d, %Y %I:%M %p")

    items = [(label.strip(), money(amount)) for label, amount in _ITEM.findall(head[5])]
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
    per_min = _PER_MIN.search(ride_line)
    unlock = sum(a for label, a in charges if label.lower().startswith("unlock fee"))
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
        per_minute=money(per_min[1]) if per_min else None,
        unlock=unlock,
        rider=head[4],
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
    try:
        amount = money(m[3])
    except ValueError:
        return None
    return LyftRenewal(local, m[2].strip(), amount, m[1])


_RESERVATION = re.compile(
    r"(?:([A-Z]+ \d{1,2}, \d{4}) AT (\d{1,2}:\d{2} [AP]M) )?"
    r"Your reservation was cancell?ed .*?(Reservation \(.*?)"
    r"(?= (?:Member|Lyft Pink) [Ss]avings| Members pay| Question about| Receipt #)"
    r".*?Receipt # (\d+)",
    re.I,
)


@dataclass(frozen=True)
class LyftReservation:
    """A bike held and then let go: Lyft charges by the minute it was held."""

    ts: datetime  # local, naive
    receipt: str
    total: float  # what the card was charged


def parse_reservation(body: str, received_at: datetime) -> LyftReservation | None:
    """A cancelled reservation's receipt, dated by its header (else when sent)."""
    m = _RESERVATION.search(_clean(body))
    if m is None:
        return None
    amounts = re.findall(_MONEY, m[3])
    try:
        if m[1]:
            ts = datetime.strptime(f"{m[1]} {m[2]}", "%B %d, %Y %I:%M %p")
        else:
            ts = received_at.astimezone(PACIFIC).replace(tzinfo=None)
        return LyftReservation(ts, m[4], money(amounts[-1])) if amounts else None
    except (ValueError, OverflowError):
        return None


def is_weekly(body: str) -> bool:
    """A weekly bill listing the week's rides; their receipts come one by one."""
    return "WEEKLY RECEIPT" in _clean(body).upper()


def is_readable(body: str, received_at: datetime) -> bool:
    """Whether the email is one we know: a ride (a group ride's too), a
    cancelled reservation, a membership or a weekly bill.

    Anything else from Lyft Bike may be a receipt whose layout changed, so the
    daily ingest reports it rather than skipping it without a word.
    """
    return (
        parse_ride(body) is not None
        or parse_renewal(body, received_at) is not None
        or parse_reservation(body, received_at) is not None
        or is_weekly(body)
    )


def unreadable_emails(db: Database) -> list[tuple[str, str]]:
    """(message_id, received_at) of each stored email no parser recognizes."""
    rows = db.execute(
        "SELECT message_id, received_at, body FROM raw_lyft_email ORDER BY received_at"
    ).fetchall()
    return [
        (message_id, received_at)
        for message_id, received_at, body in rows
        if not is_readable(body, datetime.fromisoformat(received_at))
    ]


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
    return address == SHARED_SENDER or any(
        address.endswith(f"@updates.{d}") for d in SENDER_DOMAINS
    )


def _body_text(msg: EmailMessage) -> str:
    html = msg.get_body(preferencelist=("html",))
    if html is not None:
        return html_to_text(html.get_content())
    plain = msg.get_body(preferencelist=("plain",))
    return _clean(plain.get_content()) if plain is not None else ""


# A forward by hand keeps the original's header in the body, e.g. Gmail's
# "---------- Forwarded message --------- From: Lyft Bike <no-reply@...>".
# Gmail's HTML puts the address in its own tags, so the text has spaces
# inside the brackets: "From: Lyft Bike < no-reply@... >".
_FORWARDED_FROM = re.compile(r"From:\s*(?:[^<>\n]{0,80}<)?\s*([\w.+-]+@[\w.-]+)")


def from_message(msg: EmailMessage) -> LyftEmail | None:
    """The receipt email inside msg, or None if it is not a Lyft Bike receipt.

    Takes a receipt as Lyft sent it (or auto-forwarded, which keeps Lyft's
    From), or forwarded by hand, where the rider is the sender and Lyft's
    header is quoted in the body. Lyft's other emails (a new sign-in, say,
    which names the phone and place) are dropped unread: every receipt says
    "receipt" somewhere.
    """
    sender = str(msg.get("From", ""))
    if not is_lyft_bike(sender):
        quoted = _FORWARDED_FROM.search(_body_text(msg))
        if quoted is None or not is_lyft_bike(quoted[1]):
            return None
        sender = quoted[1]
    date = msg.get("Date")
    message_id = str(msg.get("Message-ID", "")).strip()
    if not date or not message_id:
        return None
    subject, body = str(msg.get("Subject", "")), _body_text(msg)
    if "receipt" not in f"{subject} {body}".lower():
        return None
    if parseaddr(sender)[1].lower() == SHARED_SENDER and parse_ride(body) is None:
        return None
    received = parsedate_to_datetime(str(date))
    if received.tzinfo is None:
        received = received.replace(tzinfo=UTC)
    return LyftEmail(message_id, received, sender, subject, body)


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
        ensure_bike_card(db, user_id)
    return after - before


def ensure_bike_card(db: Database, user_id: str) -> None:
    """Give the user a 'Lyft Bike' card row, so the dashboard counts the rides.

    Like a bank card, it is a clipper_cards row with a made-up account number
    (``bike_account``); the rider can rename or hide it in Settings.
    """
    db.execute(
        "INSERT OR IGNORE INTO clipper_cards"
        " (id, user_id, account_number, card_name, created_at, kind)"
        " VALUES (?, ?, ?, 'Lyft Bike', ?, 'lyft')",
        [
            str(uuid.uuid4()),
            user_id,
            bike_account(user_id),
            datetime.now(UTC).isoformat(),
        ],
    )


# --- The data download ---

DOWNLOAD_FILE = "lyft_bike_scooters.csv"
DOWNLOAD_COLUMNS = (
    "reserved_at",
    "cancelled_at",
    "unlocked_at",
    "dropped_off_at",
    "start_lat",
    "start_lng",
    "destination_lat",
    "destination_lng",
    "distance_travelled_meters",
)


_TIME_COLUMNS = ("reserved_at", "cancelled_at", "dropped_off_at", "unlocked_at")


class DownloadError(ValueError):
    """The file is not Lyft's lyft_bike_scooters.csv."""


def parse_download_csv(text: str) -> list[dict[str, str]]:
    """Rows of lyft_bike_scooters.csv, every column kept as text."""
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    missing = set(DOWNLOAD_COLUMNS) - set(reader.fieldnames or ())
    if missing:
        raise DownloadError(f"not a Lyft bike file: no {', '.join(sorted(missing))}")
    rows = [{c: (row.get(c) or "").strip() for c in DOWNLOAD_COLUMNS} for row in reader]
    for n, row in enumerate(rows, start=2):
        for c in _TIME_COLUMNS:
            if row[c] and utc_text(row[c]) is None:
                raise DownloadError(f"line {n}: {c} {row[c][:40]!r} isn't a time")
    return rows


# A whole Lyft data download is a few MB; its bike file is far smaller.
MAX_UPLOAD_BYTES = 50 * 1024 * 1024
MAX_CSV_BYTES = 10 * 1024 * 1024


def read_download(path: Path) -> list[dict[str, str]]:
    """The bike rows in a data download: its folder, its zip, or the CSV."""
    if path.is_dir():
        return parse_download_csv((path / DOWNLOAD_FILE).read_text("utf-8"))
    return read_download_bytes(path.read_bytes())


def read_download_bytes(data: bytes) -> list[dict[str, str]]:
    """The bike rows in an uploaded data download (its zip) or its bike CSV.

    Only lyft_bike_scooters.csv is read; the download's other files (car
    rides, payments, places) are never opened.
    """
    if not zipfile.is_zipfile(io.BytesIO(data)):
        try:
            return parse_download_csv(data.decode("utf-8-sig"))
        except UnicodeDecodeError:
            raise DownloadError("not a zip or CSV file") from None
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        info = next(
            (i for i in zf.infolist() if i.filename.endswith(DOWNLOAD_FILE)), None
        )
        if info is None:
            raise DownloadError(f"no {DOWNLOAD_FILE} in that zip")
        if info.file_size > MAX_CSV_BYTES:
            raise DownloadError(f"{DOWNLOAD_FILE} is too big")
        try:
            return parse_download_csv(zf.read(info).decode("utf-8-sig"))
        except UnicodeDecodeError:
            raise DownloadError(f"{DOWNLOAD_FILE} isn't readable text") from None


def store_download(db: Database, user_id: str, rows: Sequence[dict[str, str]]) -> int:
    """Insert download rows not stored yet; return how many were new."""
    if not rows:
        return 0
    with db.transaction():
        count = "SELECT COUNT(*) FROM raw_lyft_ride WHERE user_id = ?"
        before = db.execute(count, [user_id]).fetchone()[0]
        insert_rows(
            db,
            "raw_lyft_ride",
            ("user_id", *DOWNLOAD_COLUMNS),
            [(user_id, *(r[c] for c in DOWNLOAD_COLUMNS)) for r in rows],
            verb="INSERT OR IGNORE",
        )
        after = db.execute(count, [user_id]).fetchone()[0]
        ensure_bike_card(db, user_id)
    return after - before


def utc_text(text: str) -> datetime | None:
    """'2026-12-17 02:03:26 UTC' -> that moment in Pacific time, naive.

    None for blank or unreadable text, so one bad stored row is skipped
    rather than stopping the rebuild.
    """
    if not text:
        return None
    try:
        moment = datetime.strptime(text.removesuffix(" UTC"), "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None
    return moment.replace(tzinfo=UTC).astimezone(PACIFIC).replace(tzinfo=None)


# Where Bay Wheels / Lyft Bike runs, as receipts name the sales tax.
BAY_AREA_TAXES = (
    "SF",
    "San Francisco",
    "Daly City",
    "Oakland",
    "Berkeley",
    "Emeryville",
    "San Jose",
)
# A ride starting farther than this from every Bay Area dock was elsewhere: the
# same Lyft account unlocks Citi Bikes in New York and bikes in other cities.
BAY_AREA_KM = 40.0


def coord(lat: str, lng: str) -> tuple[float, float] | None:
    try:
        point = float(lat), float(lng)
    except ValueError:
        return None
    if not (-90 <= point[0] <= 90 and -180 <= point[1] <= 180):  # also NaN
        return None
    return point


# --- The ride history page ---

HISTORY_COLUMNS = ("day", "start_time", "duration", "price", "bike")
_HISTORY = re.compile(
    rf"(?P<day>[A-Z][a-z]+ \d{{1,2}}, \d{{4}})\s+Price: (?P<price>{_MONEY})\s+"
    r"Start Time: (?P<start_time>\d{1,2}:\d\d [AP]M)\s+"
    r"Duration: (?P<duration>\d+ (?:hr|min|sec)(?:, \d+ (?:min|sec))*)"
    r"(?:\s+(?P<bike>\d[\d-]*)(?!\S))?"
)


def parse_history(text: str) -> list[dict[str, str]]:
    """The rides in the ride history page's text, each as the page has it."""
    return [{c: m[c] or "" for c in HISTORY_COLUMNS} for m in _HISTORY.finditer(text)]


def history_start(day: str, start_time: str) -> datetime | None:
    """When a ride in the history began (local, naive), or None if unreadable."""
    try:
        return datetime.strptime(f"{day} {start_time}", "%B %d, %Y %I:%M %p")
    except ValueError:
        return None


def history_minutes(duration: str) -> int:
    """'1 hr, 3 min' -> 63; seconds are dropped."""
    parts = {unit: int(n) for n, unit in re.findall(r"(\d+) (hr|min)", duration)}
    return parts.get("hr", 0) * 60 + parts.get("min", 0)


def store_history(db: Database, user_id: str, rows: Sequence[dict[str, str]]) -> int:
    """Insert history rows not stored yet; return how many were new."""
    if not rows:
        return 0
    with db.transaction():
        count = "SELECT COUNT(*) FROM raw_lyft_history WHERE user_id = ?"
        before = db.execute(count, [user_id]).fetchone()[0]
        insert_rows(
            db,
            "raw_lyft_history",
            ("user_id", *HISTORY_COLUMNS),
            [(user_id, *(r[c] for c in HISTORY_COLUMNS)) for r in rows],
            verb="INSERT OR IGNORE",
        )
        after = db.execute(count, [user_id]).fetchone()[0]
        ensure_bike_card(db, user_id)
    return after - before


# --- Files ---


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
        description="Store a Lyft data download (folder, zip or"
        f" {DOWNLOAD_FILE}), the ride history page's text (.txt) or receipt"
        " emails (.eml or mbox) for a user"
    )
    parser.add_argument("--email", required=True, help="the user's sign-in email")
    parser.add_argument("files", nargs="+", type=Path)
    parser.add_argument("--no-rebuild", action="store_true")
    args = parser.parse_args(argv)
    logs.configure("lyft-import")

    from clippertv.data.db import get_database

    db = get_database()
    with logs.event("lyft.import", files=len(args.files)) as ev:
        row = db.execute(
            "SELECT id FROM users WHERE email = ?", [args.email.strip().lower()]
        ).fetchone()
        if row is None:
            ev.fail("no user with that email")
            return 1
        ev["user_id"] = row[0]
        downloads = [
            p for p in args.files if p.is_dir() or p.suffix.lower() in (".zip", ".csv")
        ]
        rides = added_rides = 0
        for path in downloads:
            read = read_download(path)
            rides += len(read)
            added_rides += store_download(db, row[0], read)
        pages = [p for p in args.files if p.suffix.lower() == ".txt"]
        history = added_history = 0
        for path in pages:
            listed = parse_history(path.read_text("utf-8"))
            history += len(listed)
            added_history += store_history(db, row[0], listed)
        emails = read_files(p for p in args.files if p not in [*downloads, *pages])
        added_emails = store_emails(db, row[0], emails) if emails else 0
        ev.update(
            rides={"read": rides, "new": added_rides},
            history={"read": history, "new": added_history},
            emails={"read": len(emails), "new": added_emails},
        )
        if (added_rides or added_history or added_emails) and not args.no_rebuild:
            from clippertv.derive.rebuild import rebuild

            rebuild(db)
        unread = unreadable_emails(db)
        if unread:
            ev.fail(
                "Lyft Bike emails no parser recognizes",
                count=len(unread),
                newest=unread[-1][1],
            )
    return 0


if __name__ == "__main__":
    sys.exit(main())
