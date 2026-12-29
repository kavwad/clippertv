#!/usr/bin/env python3
"""
Clipper CSV downloader and parser.

Download CSV transaction reports from clippercard.com and parse them into
CsvRide rows.
"""

import argparse
import csv
import io
import os
import random
import re
import sys
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import date, datetime, timedelta

import requests
from bs4 import BeautifulSoup
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from clippertv import logs

HOST = "https://www.clippercard.com"
USER_AGENT = "clipper-downloader/0.3"


class ClipperError(RuntimeError):
    """A request to clippercard.com didn't give us what we asked for."""


class ClipperUnavailable(ClipperError):
    """clippercard.com refused or failed a request for reasons of its own.

    Raised only where the failure can't be the account's credentials: the login
    page refused or replaced by a block page (before credentials are sent), 429
    or 5xx, Clipper's 50x page served as a 404, or the network failing. Callers
    should retry later, not ask for a re-login.
    """


class ClipperAuthError(ClipperError):
    """Clipper turned us away after we sent credentials or used the session.

    This may mean a wrong or changed password, or a session Clipper dropped:
    Clipper's answers don't say which. Callers treat it as "sign in to Clipper
    again". Anything else that goes wrong (a bug here, a database error) is
    neither of these and should not be reported as a password problem.
    """


class ClipperSession(requests.Session):
    """A requests Session for clippercard.com that keeps the CSRF token.

    ``login()`` fills in ``csrf_token``; ``download_csv()`` sends it back.
    It also fills in ``cards``, the ones listed on the page Clipper lands on
    after signing in: None if that page couldn't be read.
    """

    def __init__(self) -> None:
        super().__init__()
        self.headers.update({"User-Agent": USER_AGENT})
        self.csrf_token: str | None = None
        self.cards: list[AccountCard] | None = None
        # Ride out short blips: connection errors, timeouts, 429 and 5xx get
        # up to three more tries, 2/4/8 s apart (or Retry-After). POSTs too:
        # a login and a CSV request are safe to repeat. The last answer is
        # returned, not raised, so callers still classify it.
        retry = Retry(
            total=3,
            backoff_factor=2,
            status_forcelist=(429, 500, 502, 503, 504),
            allowed_methods=None,
            raise_on_status=False,
        )
        self.mount("https://", HTTPAdapter(max_retries=retry))


@dataclass(frozen=True)
class AccountCard:
    """A card in a Clipper account, and the name its rider gave it there."""

    account_number: str
    nickname: str | None = None


_NA_VALUES = {"N/A", "NONE", ""}
# Clipper's order history is right from here on; asked for older months, it
# sends orders from other dates and leaves amounts out (seen Dec 2026).
ORDERS_START = date(2025, 12, 1)
_DATE_FMT = "%m/%d/%Y %H:%M:%S"
# A download holds at most this many rows. Asked for more, Clipper sends the
# newest 100 and says nothing (checked against the live site, 2026-12-29).
ROW_CAP = 100

# ---------------------------------------------------------------------------
# CSV parsing
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CsvRide:
    """One row of Clipper's ride-history CSV, with "N/A"-style blanks as None."""

    trip_id: str
    account_number: str
    start_datetime: datetime | None
    end_datetime: datetime | None
    start_location: str | None
    end_location: str | None
    fare: float | None
    operator: str
    pass_type: str | None


def _text(value: str | None) -> str | None:
    """Strip a cell; Clipper's blanks ("N/A", "NONE", "") become None."""
    if value is None:
        return None
    value = value.strip()
    return None if value.upper() in _NA_VALUES else value


def _when(value: str | None) -> datetime | None:
    value = _text(value)
    if value is None:
        return None
    try:
        return datetime.strptime(value, _DATE_FMT)
    except ValueError:
        return None


def _fare(value: str | None) -> float | None:
    value = _text(value)
    if value is None:
        return None
    return float(value.replace("$", "").replace(",", ""))


def _amount(value: str | None) -> float | None:
    """An order's dollars, "($3.50)" or "-$3.50" being money back."""
    text = _text(value)
    if text is None:
        return None
    if text.startswith("(") and text.endswith(")"):
        text = f"-{text[1:-1]}"
    return _fare(text)


_RIDE_COLUMNS = {
    "ACCOUNT NUMBER",
    "END DATE/TIME",
    "END LOCATION",
    "FARE",
    "OPERATOR",
    "PASS",
    "START DATE/TIME",
    "START LOCATION",
    "TRIP ID",
}


def parse_csv(csv_content: str) -> list[CsvRide]:
    """Parse Clipper's ride-history CSV into one CsvRide per row.

    Values are kept as Clipper sent them: only blanks become None, dates
    become datetimes and "$2.85" becomes 2.85. Rows without a TRIP ID are
    skipped, since nothing could tell a re-sent row from a new one.

    Raises ValueError for a file without the columns we know, or a start time
    we can't read, so a changed format isn't taken for no rides.
    """
    if not csv_content or not csv_content.strip():
        return []

    rides = []
    # A UTF-8 byte-order mark would otherwise stick to the first header.
    reader = csv.DictReader(io.StringIO(csv_content.removeprefix("\ufeff")))
    if missing := _RIDE_COLUMNS - set(reader.fieldnames or ()):
        raise ValueError(f"ride history has no {', '.join(sorted(missing))}")
    for row in reader:
        trip_id = _text(row.get("TRIP ID"))
        account = _text(row.get("ACCOUNT NUMBER"))
        if not trip_id or not account:
            logs.incr("csv.rows_skipped")
            continue
        start = _when(row["START DATE/TIME"])
        if start is None and _text(row["START DATE/TIME"]):
            raise ValueError("ride history has a START DATE/TIME we can't read")
        rides.append(
            CsvRide(
                trip_id=trip_id,
                account_number=account,
                start_datetime=start,
                end_datetime=_when(row.get("END DATE/TIME")),
                start_location=_text(row.get("START LOCATION")),
                end_location=_text(row.get("END LOCATION")),
                fare=_fare(row.get("FARE")),
                operator=(row.get("OPERATOR") or "").strip(),
                pass_type=_text(row.get("PASS")),
            )
        )
    return rides


@dataclass(frozen=True)
class Order:
    """One row of Clipper's order-history CSV, without its payment columns."""

    account_number: str
    order_number: str
    ordered_at: datetime
    order_type: str
    products: str
    status: str
    amount: float | None


def parse_orders(csv_content: str) -> list[Order]:
    """Parse Clipper's order-history CSV; rows with no card, order or date skipped.

    Raises ValueError for a file without the columns we know, so a changed
    format isn't taken for a history with nothing in it.
    """
    if not csv_content.strip():
        return []
    reader = csv.DictReader(io.StringIO(csv_content.removeprefix("\ufeff")))
    needed = {"ACCOUNT NUMBER", "ORDER #", "DATE", "AMOUNT", "PRODUCTS"}
    if missing := needed - set(reader.fieldnames or ()):
        raise ValueError(f"order history has no {', '.join(sorted(missing))}")
    orders = []
    for row in reader:
        account = _text(row["ACCOUNT NUMBER"])
        number = _text(row["ORDER #"])
        when = _when(row["DATE"])
        if not account or not number or when is None:
            logs.incr("orders.rows_skipped")
            continue
        orders.append(
            Order(
                account_number=account,
                order_number=number,
                ordered_at=when,
                order_type=_text(row.get("ORDER TYPE")) or "",
                products=_text(row["PRODUCTS"]) or "",
                status=_text(row.get("ORDER STATUS")) or "",
                amount=_amount(row["AMOUNT"]),
            )
        )
    return orders


# ---------------------------------------------------------------------------
# Login and download
# ---------------------------------------------------------------------------


def find_csrf_token(html_text: str) -> str:
    """Extract CSRF token from an HTML page."""
    soup = BeautifulSoup(html_text, "html.parser")
    token = soup.find("input", attrs={"name": "_csrf"})
    if not token or not token.get("value"):
        raise ClipperAuthError("CSRF token not found in HTML")
    return str(token["value"])


def login(session: ClipperSession, email: str, password: str) -> ClipperSession:
    """Login to clippercard.com using the /web-login flow."""
    resp = session.get(
        f"{HOST}/web-login",
        headers={"User-Agent": USER_AGENT},
        timeout=30,
    )
    if resp.status_code != 200:
        raise ClipperUnavailable(f"Could not get login page: {resp.status_code}")
    try:
        csrf = find_csrf_token(resp.text)
    except ClipperAuthError as e:
        # No credentials sent yet: a page without the form is a block/challenge.
        raise ClipperUnavailable(f"Login page has no login form: {e}") from e

    data = {
        "_csrf": csrf,
        "username": email,
        "password": password,
        "authFailCount": "0",
        "postLoginUrl": "",
    }
    resp2 = session.post(
        f"{HOST}/dashboard",
        data=data,
        headers={
            "User-Agent": USER_AGENT,
            "Referer": f"{HOST}/web-login",
        },
        timeout=30,
    )
    if resp2.status_code == 429 or resp2.status_code >= 500:
        raise ClipperUnavailable(f"Could not login: {resp2.status_code}")
    if resp2.status_code not in (200, 302):
        raise ClipperAuthError(f"Could not login: {resp2.status_code}")

    if _is_login_page(resp2.text):
        # Clipper answers a wrong email or password with 200 and the login
        # form again, served at /dashboard (checked against the live site,
        # Dec 2026). Without this, the failure surfaced only later, as an
        # empty CSV download that looked like a Clipper outage.
        raise ClipperAuthError("Clipper didn't accept that email and password")

    session.csrf_token = find_csrf_token(resp2.text)
    session.cards = parse_cards(resp2.text)
    logs.annotate(
        cards_listed=None if session.cards is None else len(session.cards),
    )
    return session


_CARD_ID = re.compile(r"^card-\d+$")
# The page prints the end of the card's number after its name: "Work (1234)".
_NUMBER_END = re.compile(r"\s*\(\s*\d+\s*\)\s*$")


def parse_cards(html_text: str) -> list[AccountCard] | None:
    """The cards on Clipper's signed-in page, or None if it can't be read.

    Each is a ``#card-<account number>`` inside ``#all-cards``, checked against
    the live site in Dec 2026. An empty list means the page has room for cards
    and nothing that looks like one, so "no card" is never said of a page
    whose layout changed.
    """
    every = BeautifulSoup(html_text, "html.parser").find(id="all-cards")
    if every is None:
        return None
    cards = []
    for box in every.find_all(id=_CARD_ID):
        name = box.select_one(".nickname-txt")
        text = name.get_text(" ", strip=True) if name else ""
        text = _NUMBER_END.sub("", " ".join(text.split()))[:50]
        # A card with no name of its own may show its number there.
        named = text and not re.search(r"\d{4}", text)
        cards.append(
            AccountCard(str(box["id"]).removeprefix("card-"), text if named else None)
        )
    if not cards and every.select_one("[id^=card], .nickname-txt"):
        return None
    return cards


def fetch_card_type(session: ClipperSession, account_number: str) -> str | None:
    """A card's type on its own page ("Adult", "Senior"); None if it has none."""
    resp = session.post(
        f"{HOST}/view-card-details",
        data={"_csrf": session.csrf_token, "transitAccount": account_number},
        headers={"Referer": f"{HOST}/dashboard"},
        timeout=30,
    )
    if resp.status_code != 200:
        raise ClipperUnavailable(f"Could not get card page: {resp.status_code}")
    page = BeautifulSoup(resp.text, "html.parser")
    for label in page.find_all("dt"):
        if label.get_text(strip=True).rstrip(":").casefold() == "card type":
            value = label.find_next_sibling("dd")
            return (value.get_text(" ", strip=True)[:50] or None) if value else None
    return None


_BAD_LOGIN_TEXT = "does not match our records"


def _is_login_page(html_text: str) -> bool:
    """Whether a page is Clipper's login form rather than the signed-in site.

    Matches on the error text and the "Log In" title, both seen on the live
    wrong-password page. Not on a password input: the signed-in pages haven't
    been checked for one, and a false match would fail every login.
    """
    if _BAD_LOGIN_TEXT in html_text:
        return True
    title = BeautifulSoup(html_text, "html.parser").title
    return title is not None and title.get_text(strip=True).lower() == "log in"


def validate_and_discover(
    email: str, password: str, discover: bool = True
) -> list[AccountCard] | None:
    """Validate Clipper credentials and find the account's cards.

    The page Clipper shows after signing in lists them. If it can't be read,
    or lists none, the last 7 days of rides are searched for cards, then 30.
    Without ``discover`` that search is skipped, which takes half as long.
    Returns the cards found, or None if Clipper turned the
    login away (ClipperAuthError). Raises ClipperUnavailable when Clipper
    itself refuses or fails, so callers can say "try later" instead of "wrong
    password" or "no cards". Any other error propagates.
    """
    session = ClipperSession()

    try:
        login(session, email, password)
    except ClipperAuthError:
        return None
    except requests.RequestException as e:
        # No usable answer from Clipper, so this says nothing about the password.
        raise ClipperUnavailable(f"Could not reach Clipper: {e}") from e

    if session.cards or not discover:
        return session.cards or []

    today = date.today()

    # Try 7 days first (fast), then 30 days if empty
    for days in (7, 30):
        start = (today - timedelta(days=days)).isoformat()
        end = today.isoformat()

        try:
            csv_content = download_csv(session, start, end)
        except ClipperAuthError:
            # Logged in, but the history request was refused: keep the
            # credentials and let the daily import find the cards later.
            return []
        except requests.RequestException as e:
            raise ClipperUnavailable(f"Could not reach Clipper: {e}") from e

        if not csv_content:
            continue

        try:
            rides = parse_csv(csv_content)
        except ValueError as e:
            # The login worked, so keep it; the import reports a changed file.
            logs.annotate(card_search_error=str(e))
            return []
        if not rides:
            continue

        return [AccountCard(a) for a in sorted({r.account_number for r in rides})]

    return []


def format_clip_date(date_str: str) -> str:
    """Format a YYYY-MM-DD date string as 'Month Day, Year' for Clipper API."""
    if not date_str:
        return ""
    dt = datetime.strptime(date_str, "%Y-%m-%d")
    return f"{dt.strftime('%B')} {dt.day}, {dt.year}"


def download_csv(
    session: ClipperSession, start_date: str, end_date: str, *, history: str = "trip"
) -> str:
    """Download ride history, or ("order") order history, from the Clipper API.

    Args:
        session: Authenticated requests Session.
        start_date: Start date in YYYY-MM-DD format, or empty string.
        end_date: End date in YYYY-MM-DD format, or empty string.

    Returns:
        CSV content as string; empty when the window has no rides.
    """
    if start_date and end_date:
        filter_period = f"{format_clip_date(start_date)} - {format_clip_date(end_date)}"
    else:
        filter_period = "Past 30 Days"

    csrf_token = session.csrf_token
    if not csrf_token:
        raise ClipperAuthError("No CSRF token available - login may have failed")

    headers = {
        "User-Agent": USER_AGENT,
        "Content-Type": "application/json;charset=UTF-8",
        "Accept": "*/*",
        "X-CSRF-TOKEN": csrf_token,
        "Referer": f"{HOST}/{history}History",
        "Origin": HOST,
    }

    payload = {
        "filterPeriod": filter_period,
        "filterTA": "All Clipper Cards",
    }

    # Connection errors, 429 and 5xx are retried by the session's adapter.
    # Clipper also serves its "50x" page as a 404, which only the body tells
    # apart from a real 404, so that one is retried here.
    attempts = 3
    for attempt in range(attempts):
        resp = session.post(
            f"{HOST}/download-{history}-history/CSV",
            json=payload,
            headers=headers,
            timeout=(10, 90),
        )
        is_transient_404 = resp.status_code == 404 and "50x.html" in resp.text
        if is_transient_404 and attempt < attempts - 1:
            wait = 2**attempt * 2
            logs.incr("clipper.retries_50x")
            time.sleep(wait)
            continue
        break

    if is_transient_404:
        raise ClipperUnavailable(
            "CSV download endpoint returned Clipper's 50x page as a 404."
            f" Response: {resp.text[:200]}"
        )
    if resp.status_code == 404:
        # A known Clipper server fault, not a refused login: the session was
        # accepted moments ago. Counting it against the password is what put
        # the "reconnect Clipper" banner up after a bad Clipper day.
        raise ClipperUnavailable(
            "CSV download endpoint returned 404."
            " This is a known Clipper server issue."
            f" Response: {resp.text[:200]}"
        )
    if resp.status_code >= 500:
        raise ClipperUnavailable(
            f"CSV download failed: {resp.status_code} - {resp.text[:200]}"
        )
    if resp.status_code != 200:
        # Other 4xx after login may mean the session or credentials were
        # refused, so leave it to the caller to treat as a re-login case.
        raise ClipperAuthError(
            f"CSV download failed: {resp.status_code} - {resp.text[:200]}"
        )

    if resp.text.lstrip("\ufeff \t\r\n").startswith("<"):
        raise ClipperUnavailable("Clipper sent a web page instead of a CSV")

    if not resp.text:
        # Clipper answers a window with no rides with an empty 200, no header:
        # before 2023, before the account existed, or a month off transit. A
        # first import that took this for an outage stopped at the month
        # before a rider's first ride and never finished.
        logs.incr(
            "clipper.empty_chunks" if history == "trip" else "orders.empty_chunks"
        )
    return resp.text


def _chunks(start_date: str, end_date: str, days: int = 30) -> list[tuple[str, str]]:
    """Split a date range into chunks of ``days`` days (and one more), oldest first.

    With chunks longer than a month, the newest month is still one of its own,
    so the rides a new rider sees first come quickly.
    """
    if days > 30:
        newest = date.fromisoformat(end_date) - timedelta(days=30)
        if newest > date.fromisoformat(start_date):
            before = (newest - timedelta(days=1)).isoformat()
            older = _even_chunks(start_date, before, days)
            return [*older, (newest.isoformat(), end_date)]
    return _even_chunks(start_date, end_date, days)


def _even_chunks(start_date: str, end_date: str, days: int) -> list[tuple[str, str]]:
    start = date.fromisoformat(start_date)
    end = date.fromisoformat(end_date)
    chunks = []
    while start <= end:
        chunk_end = min(start + timedelta(days=days), end)
        chunks.append((start.isoformat(), chunk_end.isoformat()))
        start = chunk_end + timedelta(days=1)
    return chunks


def _row_count(csv_text: str) -> int:
    """Rows in a CSV text, not counting its header."""
    return max(0, sum(1 for row in csv.reader(io.StringIO(csv_text)) if row) - 1)


def iter_transactions(
    session: ClipperSession,
    start_date: str,
    end_date: str,
    *,
    pause: float = 0.0,
    newest_first: bool = False,
    chunk_days: int = 30,
    history: str = "trip",
    on_answer: Callable[[date, date, str], None] | None = None,
    skip_failed: Callable[[date, date, Exception], bool] | None = None,
) -> Iterator[str]:
    """Download ride (or order) history between two dates, one CSV text per chunk.

    Ranges longer than ``chunk_days`` are asked for in chunks that long, with
    ``pause`` seconds (jittered) between them.
    ``newest_first`` asks for the latest month first, so a caller storing as
    it goes has the recent rides early. Each chunk keeps its own header;
    chunks with no text are skipped, and nothing is written to disk.

    A chunk that comes back full (``ROW_CAP``) may be missing its oldest rows,
    so its two halves are asked for instead, and theirs if they're full too.

    ``on_answer`` is told each window's first and last day and its text,
    empty ones included, before the text is yielded. ``skip_failed`` is asked
    whether to go on without a window Clipper or the network failed.
    """
    if newest_first:
        chunks = _chunks(start_date, end_date, chunk_days)
    else:
        chunks = _even_chunks(start_date, end_date, chunk_days)
        chunks.reverse()  # taken from the end of the list
    asked = False
    while chunks:
        chunk_start, chunk_end = chunks.pop()
        if asked and pause:
            time.sleep(random.uniform(pause / 2, pause * 1.5))
        asked = True
        logs.incr("clipper.chunks" if history == "trip" else "orders.chunks")
        try:
            text = download_csv(session, chunk_start, chunk_end, history=history)
        except (ClipperUnavailable, requests.RequestException) as e:
            window = (date.fromisoformat(chunk_start), date.fromisoformat(chunk_end))
            if skip_failed and skip_failed(*window, e):
                continue
            raise
        if _row_count(text) >= ROW_CAP:
            if chunk_start < chunk_end:
                logs.incr("clipper.chunks_split")
                first, last = map(date.fromisoformat, (chunk_start, chunk_end))
                middle = first + (last - first) // 2
                older = (chunk_start, middle.isoformat())
                newer = ((middle + timedelta(days=1)).isoformat(), chunk_end)
                chunks += [older, newer] if newest_first else [newer, older]
                continue
            logs.error("clipper.day_full", history=history, day=chunk_start)
        if on_answer:
            on_answer(
                date.fromisoformat(chunk_start), date.fromisoformat(chunk_end), text
            )
        if text:
            yield text


def iter_orders(
    session: ClipperSession, start_date: str, end_date: str, *, pause: float = 0.0
) -> Iterator[str]:
    """Order history between two dates, one CSV text per chunk, oldest first."""
    return iter_transactions(
        session, start_date, end_date, pause=pause, history="order"
    )


def download_transactions(
    session: ClipperSession, start_date: str, end_date: str, *, pause: float = 0.0
) -> list[str]:
    """All of ``iter_transactions``, oldest chunk first, as a list."""
    return list(iter_transactions(session, start_date, end_date, pause=pause))


# ---------------------------------------------------------------------------
# CLI: download only (ingesting goes through clippertv-ingest)
# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    """Save one Clipper account's ride-history CSVs to files, for inspection.

    Storing rides is the ingest's job (``clippertv-ingest``, or
    ``clippertv-ingest --file`` for a saved CSV), so this never touches the DB.
    """
    parser = argparse.ArgumentParser(
        description="Download Clipper ride-history CSVs to files (no database)."
    )
    parser.add_argument("--email", required=True, help="clippercard.com email")
    parser.add_argument(
        "--password",
        help="clippercard.com password (default: $CLIPPER_PASSWORD, else prompt)",
    )
    parser.add_argument("--days", type=int, default=30, help="Days back (default 30)")
    parser.add_argument("--start", help="Start date, YYYY-MM-DD (overrides --days)")
    parser.add_argument("--end", help="End date, YYYY-MM-DD (default today)")
    parser.add_argument("--output", default="downloads", help="Directory for CSVs")
    args = parser.parse_args(argv)
    logs.configure("clipper-download")

    password = args.password or os.environ.get("CLIPPER_PASSWORD")
    if not password:
        import getpass

        password = getpass.getpass("Clipper password: ")
    end = args.end or date.today().isoformat()
    start = (
        args.start or (date.fromisoformat(end) - timedelta(days=args.days)).isoformat()
    )

    session = ClipperSession()
    try:
        login(session, args.email, password)
        texts = download_transactions(session, start, end)
    except ClipperError as e:
        sys.stderr.write(f"{type(e).__name__}: {e}\n")
        return 1

    os.makedirs(args.output, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    for i, text in enumerate(texts, 1):
        path = os.path.join(args.output, f"clipper-{start}-{end}-{stamp}-{i}.csv")
        with open(path, "w") as f:
            f.write(text)
        print(f"{path}: {len(parse_csv(text))} ride(s)")
    if not texts:
        print(f"No rides between {start} and {end}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
