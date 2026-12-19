#!/usr/bin/env python3
"""
Clipper CSV downloader and parser.

Download CSV transaction reports from clippercard.com and parse them into
CsvRide rows.
"""

import argparse
import csv
import io
import logging
import os
import sys
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta

import requests
from bs4 import BeautifulSoup

log = logging.getLogger(__name__)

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
    """

    def __init__(self) -> None:
        super().__init__()
        self.headers.update({"User-Agent": USER_AGENT})
        self.csrf_token: str | None = None


_NA_VALUES = {"N/A", "NONE", ""}
_DATE_FMT = "%m/%d/%Y %H:%M:%S"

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


def parse_csv(csv_content: str) -> list[CsvRide]:
    """Parse Clipper's ride-history CSV into one CsvRide per row.

    Values are kept as Clipper sent them: only blanks become None, dates
    become datetimes and "$2.85" becomes 2.85. Rows without a TRIP ID are
    skipped, since nothing could tell a re-sent row from a new one.
    """
    if not csv_content or not csv_content.strip():
        return []

    rides = []
    # A UTF-8 byte-order mark would otherwise stick to the first header.
    text = csv_content.removeprefix("\ufeff")
    for row in csv.DictReader(io.StringIO(text)):
        trip_id = _text(row.get("TRIP ID"))
        account = _text(row.get("ACCOUNT NUMBER"))
        if not trip_id or not account:
            log.warning("Skipping a CSV row without a trip ID or account")
            continue
        rides.append(
            CsvRide(
                trip_id=trip_id,
                account_number=account,
                start_datetime=_when(row.get("START DATE/TIME")),
                end_datetime=_when(row.get("END DATE/TIME")),
                start_location=_text(row.get("START LOCATION")),
                end_location=_text(row.get("END LOCATION")),
                fare=_fare(row.get("FARE")),
                operator=(row.get("OPERATOR") or "").strip(),
                pass_type=_text(row.get("PASS")),
            )
        )
    return rides


# ---------------------------------------------------------------------------
# Download functions (migrated from pdf/downloader.py)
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
    return session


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


def validate_and_discover(email: str, password: str) -> list[str] | None:
    """Validate Clipper credentials and discover associated card account numbers.

    Tries a 7-day window first, then 30 days if no cards found.
    Returns account_number list on success, or None if Clipper turned the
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

        rides = parse_csv(csv_content)
        if not rides:
            continue

        return sorted({r.account_number for r in rides})

    return []


def format_clip_date(date_str: str) -> str:
    """Format a YYYY-MM-DD date string as 'Month Day, Year' for Clipper API."""
    if not date_str:
        return ""
    dt = datetime.strptime(date_str, "%Y-%m-%d")
    return f"{dt.strftime('%B')} {dt.day}, {dt.year}"


def download_csv(
    session: ClipperSession,
    start_date: str,
    end_date: str,
    dry_run: bool = False,
) -> str | None:
    """Download transaction history as CSV from the Clipper API.

    Args:
        session: Authenticated requests Session.
        start_date: Start date in YYYY-MM-DD format, or empty string.
        end_date: End date in YYYY-MM-DD format, or empty string.
        dry_run: If True, print intent but do not make request.

    Returns:
        CSV content as string, or None on dry run.
    """
    if start_date and end_date:
        filter_period = f"{format_clip_date(start_date)} - {format_clip_date(end_date)}"
    else:
        filter_period = "Past 30 Days"

    if dry_run:
        print(f"[DRY RUN] Would download CSV with filter: {filter_period}")
        return None

    csrf_token = session.csrf_token
    if not csrf_token:
        raise ClipperAuthError("No CSRF token available - login may have failed")

    headers = {
        "User-Agent": USER_AGENT,
        "Content-Type": "application/json;charset=UTF-8",
        "Accept": "*/*",
        "X-CSRF-TOKEN": csrf_token,
        "Referer": f"{HOST}/tripHistory",
        "Origin": HOST,
    }

    payload = {
        "filterPeriod": filter_period,
        "filterTA": "All Clipper Cards",
    }

    max_retries = 3
    for attempt in range(max_retries):
        try:
            resp = session.post(
                f"{HOST}/download-trip-history/CSV",
                json=payload,
                headers=headers,
                timeout=60,
            )
        except (requests.ConnectionError, requests.Timeout) as e:
            if attempt < max_retries - 1:
                wait = 2**attempt * 2
                log.warning(
                    "Connection error on attempt %d/%d: %s. Retrying in %ds...",
                    attempt + 1,
                    max_retries,
                    e,
                    wait,
                )
                time.sleep(wait)
                continue
            raise

        is_server_error = resp.status_code >= 500
        is_transient_404 = resp.status_code == 404 and "50x.html" in resp.text
        if (is_server_error or is_transient_404) and attempt < max_retries - 1:
            wait = 2**attempt * 2
            log.warning(
                "Server error (%d) on attempt %d/%d. Retrying in %ds...",
                resp.status_code,
                attempt + 1,
                max_retries,
                wait,
            )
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

    if not resp.text:
        # A CSV with no rides still has its header, so empty means Clipper failed.
        raise ClipperUnavailable(
            "CSV download returned empty content."
            " This appears to be a Clipper server issue."
            " The endpoint exists but is not returning data."
        )

    return resp.text


def _monthly_chunks(start_date: str, end_date: str) -> list[tuple[str, str]]:
    """Split a date range into monthly chunks of at most 30 days."""
    start = date.fromisoformat(start_date)
    end = date.fromisoformat(end_date)
    chunks = []
    while start < end:
        chunk_end = min(start + timedelta(days=30), end)
        chunks.append((start.isoformat(), chunk_end.isoformat()))
        start = chunk_end + timedelta(days=1)
    return chunks


def download_transactions(
    session: ClipperSession,
    output_dir: str,
    start_date: str,
    end_date: str,
    dry_run: bool,
) -> list[dict]:
    """Download transactions as CSV and save to file.

    Ranges longer than 30 days are split into monthly chunks to avoid
    server timeouts.

    Returns:
        List of dicts with 'path' and 'content' keys, or empty list on dry run.
    """
    if start_date and end_date:
        chunks = _monthly_chunks(start_date, end_date)
    else:
        chunks = [(start_date, end_date)]

    all_lines: list[str] = []
    header: str | None = None

    for i, (chunk_start, chunk_end) in enumerate(chunks):
        if len(chunks) > 1:
            print(
                f"Downloading chunk {i + 1}/{len(chunks)}: {chunk_start} to {chunk_end}"
            )
        csv_content = download_csv(session, chunk_start, chunk_end, dry_run)

        if dry_run or not csv_content:
            continue

        lines = csv_content.strip().splitlines()
        if header is None:
            header = lines[0]
            all_lines.append(header)
        all_lines.extend(lines[1:])

    if dry_run or not all_lines:
        return []

    combined = "\n".join(all_lines) + "\n"

    os.makedirs(output_dir, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    filename = os.path.join(output_dir, f"clipper-transactions-{timestamp}.csv")

    with open(filename, "w") as f:
        f.write(combined)

    print(f"Saved CSV: {filename}")
    return [{"path": filename, "content": combined}]


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Download CSV transaction reports from clippercard.com."
    )
    parser.add_argument("--email", help="Login email (for manual one-off use)")
    parser.add_argument("--password", help="Password (for manual one-off use)")
    parser.add_argument(
        "--output",
        default="downloads",
        help="Output directory for CSV files",
    )
    parser.add_argument(
        "--start",
        dest="start_date",
        default="",
        help="Start date for transaction range (YYYY-MM-DD format, optional)",
    )
    parser.add_argument(
        "--end",
        dest="end_date",
        default="",
        help="End date for transaction range (YYYY-MM-DD format, optional)",
    )
    parser.add_argument(
        "--last-month",
        action="store_true",
        dest="last_month",
        help="Download last month's transactions (overrides start/end dates)",
    )
    parser.add_argument(
        "--days",
        type=int,
        default=0,
        help="Download the last N days of transactions (overrides start/end dates)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        dest="dry_run",
        help="Test run without downloading (validates login only)",
    )
    parser.add_argument(
        "--ingest",
        action="store_true",
        dest="ingest",
        help="After downloading, process and load transactions into the data store",
    )
    parser.add_argument(
        "--ingest-file",
        dest="ingest_file",
        nargs="+",
        help="Ingest one or more existing CSV files into the data store"
        " (skips download)",
    )
    return parser.parse_args()


def _load_accounts_from_db() -> list[dict]:
    """Load accounts from the users table via UserStore."""
    from clippertv.data.user_store import UserStore

    store = UserStore.from_env()
    users = store.get_all_users_with_credentials()
    accounts = []
    for user in users:
        creds = store.decrypt_user_credentials(user)
        if not creds:
            sys.stderr.write(
                f"Warning: could not decrypt credentials for {user.email}\n"
            )
            continue
        accounts.append(
            {
                "name": user.name or user.email,
                "email": creds["username"],
                "password": creds["password"],
            }
        )
    return accounts


def _store_and_report(csv_content: str) -> None:
    """Store one CSV's rides raw, the same way the scheduled ingest does."""
    from clippertv.data.db import get_database
    from clippertv.ingest.pipeline import store_rides

    result = store_rides(get_database(), parse_csv(csv_content))
    print(f"  {result.new} new and {result.updated} corrected ride(s)")


def _rebuild() -> None:
    from clippertv.data.db import get_database
    from clippertv.derive.rebuild import rebuild

    built = rebuild(get_database())
    print(f"Rebuilt totals from {len(built.boardings)} boardings")


def main() -> int:
    """CLI entry point for Clipper CSV downloader."""
    args = _parse_args()

    if args.ingest_file:
        for filepath in args.ingest_file:
            print(f"Ingesting {filepath}...")
            with open(filepath) as f:
                _store_and_report(f.read())
        _rebuild()
        return 0

    if args.email or args.password:
        if not args.email or not args.password:
            sys.stderr.write("Both --email and --password are required\n")
            return 2
        accounts = [
            {
                "name": "manual",
                "email": args.email,
                "password": args.password,
            }
        ]
    else:
        accounts = _load_accounts_from_db()
        if not accounts:
            sys.stderr.write(
                "No accounts with credentials in database.\n"
                "Use --email/--password for manual login.\n"
            )
            return 2

    start_date = args.start_date
    end_date = args.end_date
    if args.last_month:
        today = date.today()
        first = today.replace(day=1)
        last = first - timedelta(days=1)
        start_date = last.replace(day=1).strftime("%Y-%m-%d")
        end_date = last.strftime("%Y-%m-%d")
        print(f"Using last month date range: {start_date} to {end_date}")
    elif args.days > 0:
        today = date.today()
        start_date = (today - timedelta(days=args.days)).strftime("%Y-%m-%d")
        end_date = today.strftime("%Y-%m-%d")
        print(f"Using last {args.days} days: {start_date} to {end_date}")

    if args.dry_run:
        print("[DRY RUN] Testing login and CSV download parameters...")
    else:
        print("Downloading CSV transaction reports...")

    all_downloaded = []
    for account in accounts:
        name, email, pw = account["name"], account["email"], account["password"]
        if len(accounts) > 1:
            print(f"\n=== Processing account: {name} ({email}) ===")
        session = ClipperSession()
        try:
            login(session, email, pw)
            results = download_transactions(
                session, args.output, start_date, end_date, args.dry_run
            )
            all_downloaded.extend(results)
        except Exception as e:
            sys.stderr.write(f"Error for {name}: {e}\n")
            return 1

    if args.ingest and not args.dry_run:
        for download in all_downloaded:
            _store_and_report(download["content"])
        _rebuild()

    if args.dry_run:
        print("\n[DRY RUN] Test completed successfully.")
    else:
        print(
            f"\nCSV downloads completed for {len(accounts)} user(s). "
            f"Files saved to: {args.output}"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
