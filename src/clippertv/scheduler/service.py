"""Scheduled ingestion service.

Loads Clipper credentials from the users table, downloads recent
transactions, and ingests them. In production it is triggered by the
Modal cron in ``modal_app.py``; any other scheduler can call it too.
"""

from __future__ import annotations

import json
import logging
import random
import sys
import time
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime, timedelta

import requests

from clippertv.ingest.clipper import (
    ClipperAuthError,
    ClipperSession,
    ClipperUnavailable,
    download_transactions,
    login,
    parse_csv,
)
from clippertv.ingest.pipeline import StoreResult, store_rides

log = logging.getLogger(__name__)


# A run reaches back at least ``days``, and further when the last successful
# fetch is older, so a missed day (or week) backfills on its own. Capped so a
# long-dead account doesn't ask Clipper for years of history every morning.
MAX_CATCHUP_DAYS = 65

# Clipper failures in a row before the user is asked to reconnect. Clipper's
# answers don't tell a wrong password from a dropped session, so one bad
# morning shouldn't put a banner on the dashboard.
REAUTH_AFTER_FAILURES = 3

# After the first pass, accounts that failed on Clipper's side get one more
# try this long after, so a short outage doesn't cost a day.
RETRY_AFTER_SECONDS = 120


@dataclass
class IngestionResult:
    account: str
    new_rows: int
    error: str | None = None
    # A failure that is likely to clear by itself (Clipper or the network,
    # first time in a row). Health checks can let these pass.
    transient: bool = False
    # Clipper or the network failed (not the login): worth another try.
    retryable: bool = False
    user_id: str | None = None
    # Rows Clipper sent, new or not, and each card's newest ride among them.
    seen_rows: int = 0
    newest: dict[str, str] = field(default_factory=dict)
    # Operator and PASS names never stored before this run (see StoreResult).
    new_operators: list[str] = field(default_factory=list)
    new_passes: list[str] = field(default_factory=list)

    @property
    def first_sightings(self) -> list[str]:
        """'operator X' / 'pass Y' for each name seen for the first time."""
        return [f"operator {o!r}" for o in self.new_operators] + [
            f"pass {p!r}" for p in self.new_passes
        ]


def lookback_start(today: date, days: int, last_fetched: datetime | None) -> date:
    """First day to download: ``days`` back, or back to the last fetch."""
    start = today - timedelta(days=days)
    if last_fetched is not None:
        # One day of overlap before the last fetch; TRIP ID dedup absorbs it.
        # Only this automatic extension is capped, never the requested window.
        catch_up = last_fetched.date() - timedelta(days=1)
        floor = today - timedelta(days=MAX_CATCHUP_DAYS)
        start = min(start, max(catch_up, floor))
    return start


def _build_user_store():
    """Build a UserStore from environment config."""
    from clippertv.data.user_store import UserStore

    return UserStore.from_env()


def _store_downloads(store, user_id: str | None, texts: list[str]) -> StoreResult:
    """Store each downloaded CSV raw, then add any card seen for the first time.

    With no ``user_id`` (a CSV loaded from a file), new cards aren't added.
    """
    from clippertv.data.db import get_database

    total = StoreResult()
    accounts: set[str] = set()
    for text in texts:
        result = store_rides(get_database(), parse_csv(text))
        total.new += result.new
        total.updated += result.updated
        total.seen += result.seen
        for account, when in result.newest.items():
            if when > total.newest.get(account, ""):
                total.newest[account] = when
        accounts.update(result.accounts)
        total.new_operators = sorted({*total.new_operators, *result.new_operators})
        total.new_passes = sorted({*total.new_passes, *result.new_passes})
    if accounts and user_id:
        store.discover_and_sync_cards(user_id, sorted(accounts))
    total.accounts = sorted(accounts)
    return total


def run_ingestion(
    *,
    days: int = 30,
    dry_run: bool = False,
    retry_flagged: bool = True,
    pause: float = 0.0,
    only: str | None = None,
    trigger: str = "cli",
    retry_after: float = RETRY_AFTER_SECONDS,
) -> list[IngestionResult]:
    """Download and ingest recent transactions for all users with credentials.

    Each run (not dry runs) is logged in ``ingest_runs`` with ``trigger``, so
    a run can be found after the scheduler's own logs expire.

    Reads Clipper credentials from the users table. Each user corresponds
    to one Clipper account. Downloads all cards' transactions and auto-discovers
    new cards.

    Args:
        days: Number of days to look back, at least. A user whose last
            successful fetch is older is fetched back to it (up to
            ``MAX_CATCHUP_DAYS``), so a missed run fills in on the next one.
        dry_run: If True, validate logins only.
        retry_flagged: If False, skip users already asked to reconnect Clipper,
            so a daily run doesn't keep trying a password that may be wrong.
        pause: Seconds (jittered) to wait between accounts' logins.
        only: Run just the user whose sign-in email starts with this
            (case-insensitive). Raises ValueError unless exactly one matches.
        trigger: What started the run, as logged (e.g. "daily", "manual").
        retry_after: Seconds before one more try for accounts that failed on
            Clipper's side (negative: no retry).

    Returns:
        Per-account results with row counts or errors.
    """
    if dry_run:
        return _run(days, dry_run, retry_flagged, pause, only, retry_after)
    run_id = _start_run(trigger, only)
    try:
        results = _run(days, dry_run, retry_flagged, pause, only, retry_after)
    except BaseException:
        _finish_run(run_id, [], crashed=True)
        raise
    _finish_run(run_id, results)
    return results


def _run(
    days: int,
    dry_run: bool,
    retry_flagged: bool,
    pause: float,
    only: str | None,
    retry_after: float,
) -> list[IngestionResult]:
    store = _build_user_store()
    users = store.get_all_users_with_credentials()
    if only:
        wanted = only.strip().lower()
        matches = [u for u in users if u.email.lower().startswith(wanted)]
        if len(matches) != 1:
            raise ValueError(
                f"--only {only!r} matches {len(matches)} user(s) with Clipper"
                " credentials; it must match exactly one"
            )
        users = matches
        retry_flagged = True  # asked for by name
    if not retry_flagged:
        for user in users:
            if user.needs_reauth:
                # Clipper has turned this login away for days. Don't keep
                # trying a password that may be wrong; the weekly run retries.
                log.info("Skipping user %s until they reconnect Clipper", user.id)
        users = [u for u in users if not u.needs_reauth]
    if not users:
        log.warning("No users to fetch")
        return []

    today = date.today()
    by_user: dict[str, IngestionResult] = {}
    for i, user in enumerate(users):
        if i and pause:
            # Space logins out so several accounts don't hit Clipper at once.
            time.sleep(random.uniform(pause / 2, pause * 1.5))
        by_user[user.id] = _fetch_user(store, user, today, days, dry_run)

    # One more try for accounts Clipper or the network let down. A second
    # failure isn't counted again: one bad morning is one failure.
    retry = [u for u in users if by_user[u.id].retryable]
    if retry and retry_after >= 0:
        log.info("Retrying %d account(s) in %ds", len(retry), retry_after)
        time.sleep(retry_after)
        for user in retry:
            again = _fetch_user(store, user, today, days, dry_run, count=False)
            # Keep the first outcome only if Clipper failed the same way
            # again; success, or a different kind of error (our parse, the
            # database, a refused login), is the run's real result.
            if not again.retryable:
                by_user[user.id] = again

    results = [by_user[u.id] for u in users]
    if not dry_run and any(r.error is None for r in results):
        failed = _rebuild()
        if failed:
            results.append(failed)
    return results


def _fetch_user(
    store, user, today: date, days: int, dry_run: bool, *, count: bool = True
) -> IngestionResult:
    """Log in as one user, download their recent rides and store them.

    Clipper's own failures count toward the user's failure streak (with
    ``count``); a refused login can lead to a reconnect request.
    """
    result = IngestionResult(account=user.id, new_rows=0, user_id=user.id)

    def failed(error: str, *, auth: bool | None) -> IngestionResult:
        result.error = error
        if auth is None:  # our bug or the database: not Clipper's, not counted
            return result
        result.retryable = not auth
        if count:
            try:
                streak = store.record_fetch_failure(
                    user.id, flag_reauth_at=REAUTH_AFTER_FAILURES if auth else None
                )
            except Exception:
                log.exception("Failed to record the failure for user %s", user.id)
                streak = 0
            result.transient = streak == 1
        return result

    creds = store.decrypt_user_credentials(user)
    if not creds:
        # Counted as a failure, so a rotated ENCRYPTION_KEY fails the run's
        # health check instead of reporting "0 failure(s)".
        log.warning("Failed to decrypt credentials for user %s", user.id)
        return failed("could not decrypt stored credentials", auth=None)

    email = creds["username"]
    result.account = email
    start = lookback_start(today, days, user.last_fetched_at).isoformat()
    log.info("Fetching %s (%s to %s)", email, start, today.isoformat())

    session = ClipperSession()
    try:
        login(session, email, creds["password"])
        if dry_run:
            return result
        texts = download_transactions(session, start, today.isoformat())
    except ClipperAuthError as e:
        log.error("Clipper turned away %s: %s", email, e)
        return failed(str(e), auth=True)
    except (requests.RequestException, ClipperUnavailable) as e:
        # Clipper or the network failed, not the credentials.
        log.error("Clipper/network error for %s: %s", email, e)
        return failed(str(e), auth=False)
    except Exception as e:
        log.exception("Download failed for %s", email)
        return failed(f"{type(e).__name__}: {e}", auth=None)

    fetched_at = datetime.now(UTC)
    try:
        stored = _store_downloads(store, user.id, texts)
        # Login, download and store succeeded: the data is current as of
        # now, and any reauth flag left by past failures is stale.
        store.record_fetch_success(user.id, fetched_at)
    except Exception as e:
        # A bad CSV or a database error fails this account, not the run.
        log.exception("Storing rides failed for %s", email)
        return failed(f"{type(e).__name__}: {e}", auth=None)

    log.info(
        "%s: %d row(s) from Clipper, %d new, %d corrected; newest %s",
        email,
        stored.seen,
        stored.new,
        stored.updated,
        stored.newest or "none",
    )
    result.new_rows = stored.new
    result.seen_rows = stored.seen
    result.newest = stored.newest
    result.new_operators = stored.new_operators
    result.new_passes = stored.new_passes
    if result.first_sightings:
        log.warning("First time seen: %s", ", ".join(result.first_sightings))
    return result


def ingest_files(paths: list[str]) -> list[IngestionResult]:
    """Store ride-history CSVs saved from clippercard.com, then rebuild.

    For history the scheduled fetch can't reach. Cards new to the database
    aren't added (a file doesn't say whose they are); connect the account in
    Settings for that. Logged in ingest_runs like any run.
    """
    run_id = _start_run("file", None)
    try:
        results = []
        for path in paths:
            with open(path) as f:
                stored = _store_downloads(None, None, [f.read()])
            log.info("%s: %d row(s), %d new", path, stored.seen, stored.new)
            results.append(
                IngestionResult(
                    account=path,
                    new_rows=stored.new,
                    seen_rows=stored.seen,
                    newest=stored.newest,
                    new_operators=stored.new_operators,
                    new_passes=stored.new_passes,
                )
            )
        failed = _rebuild()
        if failed:
            results.append(failed)
    except BaseException:
        _finish_run(run_id, [], crashed=True)
        raise
    _finish_run(run_id, results)
    return results


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S")


def _start_run(trigger: str, only: str | None) -> int | None:
    """Log the start of a run in ingest_runs; best effort (None on failure)."""
    from clippertv.data.db import get_database

    label = f"{trigger} --only {only}" if only else trigger
    try:
        db = get_database()
        with db.transaction():
            cur = db.execute(
                "INSERT INTO ingest_runs (started_at, trigger, status)"
                " VALUES (?, ?, 'running')",
                [_now(), label],
            )
        return cur.lastrowid
    except Exception:
        log.exception("Could not log the start of the run")
        return None


def _finish_run(
    run_id: int | None, results: list[IngestionResult], *, crashed: bool = False
) -> None:
    """Record a run's outcome. Account emails stay out; user ids identify."""
    if run_id is None:
        return
    from clippertv.data.db import get_database

    failures = [r for r in results if r.error]
    status = "crashed" if crashed else ("failed" if failures else "ok")
    detail = [
        {k: v for k, v in asdict(r).items() if k != "account"}
        | ({"step": r.account} if r.user_id is None else {})
        for r in results
    ]
    try:
        db = get_database()
        with db.transaction():
            db.execute(
                "UPDATE ingest_runs SET finished_at = ?, status = ?, accounts = ?,"
                " new_rows = ?, failures = ?, detail = ? WHERE id = ?",
                [
                    _now(),
                    status,
                    len(results),
                    sum(r.new_rows for r in results),
                    len(failures),
                    json.dumps(detail),
                    run_id,
                ],
            )
    except Exception:
        log.exception("Could not log the end of run %s", run_id)


def _rebuild() -> IngestionResult | None:
    """Rebuild the derived tables from everything stored; a failure, if any."""
    from clippertv.data.db import get_database
    from clippertv.derive.rebuild import rebuild

    try:
        rebuild(get_database())
    except Exception as e:
        log.exception("Rebuilding the derived tables failed")
        return IngestionResult(
            account="(rebuild)", new_rows=0, error=f"{type(e).__name__}: {e}"
        )
    return None


def main(argv: list[str] | None = None) -> int:
    """CLI entry point for scheduled ingestion."""
    import argparse

    parser = argparse.ArgumentParser(
        description="Run scheduled Clipper CSV ingestion for all accounts."
    )
    parser.add_argument(
        "--days",
        type=int,
        default=7,
        help="Days to look back at least (default: 7; further back to each"
        " user's last fetch)",
    )
    parser.add_argument(
        "--file",
        nargs="+",
        metavar="CSV",
        help="Store CSVs saved from clippercard.com instead of fetching",
    )
    parser.add_argument("--dry-run", action="store_true", help="Validate login only")
    parser.add_argument(
        "--only",
        metavar="EMAIL_PREFIX",
        help="Run just the user whose sign-in email starts with this",
    )
    parser.add_argument("--verbose", "-v", action="store_true", help="Verbose logging")
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    if args.file and args.dry_run:
        parser.error("--dry-run only checks logins; it can't be used with --file")
    if args.file:
        results = ingest_files(args.file)
    else:
        results = run_ingestion(days=args.days, dry_run=args.dry_run, only=args.only)

    total_new = 0
    failures = 0
    for r in results:
        if r.error:
            failures += 1
            log.error("FAIL %s: %s", r.account, r.error)
        else:
            total_new += r.new_rows
            log.info(
                "OK   %s: %d row(s) from Clipper, %d new; newest %s",
                r.account,
                r.seen_rows,
                r.new_rows,
                r.newest or "none",
            )

    firsts = sorted({f for r in results for f in r.first_sightings})
    if firsts:
        log.warning("First time seen (check how it displays): %s", ", ".join(firsts))
    log.info(
        "Done: %d account(s), %d new rows, %d failure(s)",
        len(results),
        total_new,
        failures,
    )

    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
