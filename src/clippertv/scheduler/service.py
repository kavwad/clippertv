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


@dataclass
class IngestionResult:
    account: str
    new_rows: int
    error: str | None = None
    # A failure that is likely to clear by itself (Clipper or the network,
    # first time in a row). Health checks can let these pass.
    transient: bool = False
    user_id: str | None = None
    # Rows Clipper sent, new or not, and each card's newest ride among them.
    seen_rows: int = 0
    newest: dict[str, str] = field(default_factory=dict)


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


def _store_downloads(store, user_id: str, downloads: list[dict]) -> StoreResult:
    """Store each downloaded CSV raw, then add any card seen for the first time."""
    from clippertv.data.db import get_database

    total = StoreResult()
    accounts: set[str] = set()
    for download in downloads:
        result = store_rides(get_database(), parse_csv(download["content"]))
        total.new += result.new
        total.updated += result.updated
        total.seen += result.seen
        for account, when in result.newest.items():
            if when > total.newest.get(account, ""):
                total.newest[account] = when
        accounts.update(result.accounts)
    if accounts:
        store.discover_and_sync_cards(user_id, sorted(accounts))
    total.accounts = sorted(accounts)
    return total


def run_ingestion(
    *,
    days: int = 30,
    output_dir: str = "downloads",
    dry_run: bool = False,
    retry_flagged: bool = True,
    pause: float = 0.0,
    only: str | None = None,
    trigger: str = "cli",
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
        output_dir: Directory for downloaded CSVs.
        dry_run: If True, validate login only.
        retry_flagged: If False, skip users already asked to reconnect Clipper,
            so a daily run doesn't keep trying a password that may be wrong.
        pause: Seconds (jittered) to wait between accounts' logins.
        only: Run just the user whose sign-in email starts with this
            (case-insensitive). Raises ValueError unless exactly one matches.
        trigger: What started the run, as logged (e.g. "daily", "manual").

    Returns:
        Per-account results with row counts or errors.
    """
    if dry_run:
        return _run(days, output_dir, dry_run, retry_flagged, pause, only)
    run_id = _start_run(trigger, only)
    try:
        results = _run(days, output_dir, dry_run, retry_flagged, pause, only)
    except BaseException:
        _finish_run(run_id, [], crashed=True)
        raise
    _finish_run(run_id, results)
    return results


def _run(
    days: int,
    output_dir: str,
    dry_run: bool,
    retry_flagged: bool,
    pause: float,
    only: str | None,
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
    if not users:
        log.warning("No users with credentials in database")
        return []

    today = date.today()
    end_date = today.isoformat()

    results: list[IngestionResult] = []

    def clipper_failed(user_id: str, account: str, error: str, *, auth: bool) -> None:
        """Count a Clipper failure against the user and record the result."""
        streak = 0
        try:
            streak = store.record_fetch_failure(
                user_id, flag_reauth_at=REAUTH_AFTER_FAILURES if auth else None
            )
        except Exception:
            log.exception("Failed to record the failure for user %s", user_id)
        results.append(
            IngestionResult(
                account=account,
                new_rows=0,
                error=error,
                transient=streak == 1,
                user_id=user_id,
            )
        )

    first = True
    for user in users:
        if user.needs_reauth and not retry_flagged:
            # Clipper has turned this login away for days. Don't keep trying a
            # password that may be wrong (lockouts); the weekly run retries.
            log.info("Skipping user %s until they reconnect Clipper", user.id)
            continue

        creds = store.decrypt_user_credentials(user)
        if not creds:
            log.warning("Failed to decrypt credentials for user %s", user.id)
            # Count it, so a rotated ENCRYPTION_KEY fails the run's health check
            # instead of reporting "0 failure(s)".
            results.append(
                IngestionResult(
                    account=user.id,
                    new_rows=0,
                    error="could not decrypt stored credentials",
                    user_id=user.id,
                )
            )
            continue

        if not first and pause:
            # Space logins out so several accounts don't hit Clipper at once.
            time.sleep(random.uniform(pause / 2, pause * 1.5))
        first = False

        email = creds["username"]
        password = creds["password"]
        start_date = lookback_start(today, days, user.last_fetched_at).isoformat()
        log.info("Processing account: %s (%s to %s)", email, start_date, end_date)

        session = ClipperSession()
        try:
            login(session, email, password)
            downloads = download_transactions(
                session, output_dir, start_date, end_date, dry_run
            )
        except (requests.RequestException, ClipperUnavailable) as e:
            # Clipper or the network failed, not the credentials: no re-login.
            log.error("Transient Clipper/network error for %s: %s", email, e)
            clipper_failed(user.id, email, str(e), auth=False)
            continue
        except ClipperAuthError as e:
            log.error("Clipper turned away the login for %s: %s", email, e)
            clipper_failed(user.id, email, str(e), auth=True)
            continue
        except Exception as e:
            # Our own bug or a database error: fail this account loudly, but
            # don't tell the user their Clipper password stopped working.
            log.exception("Download failed for %s", email)
            results.append(
                IngestionResult(
                    account=email,
                    new_rows=0,
                    error=f"{type(e).__name__}: {e}",
                    user_id=user.id,
                )
            )
            continue

        if dry_run:
            results.append(IngestionResult(account=email, new_rows=0, user_id=user.id))
            continue
        fetched_at = datetime.now(UTC)
        try:
            stored = _store_downloads(store, user.id, downloads)
            # Login, download and store succeeded: the data is current as of
            # now, and any reauth flag left by past failures is stale.
            store.record_fetch_success(user.id, fetched_at)
        except Exception as e:
            # A bad CSV or a database error fails this account, not the run.
            log.exception("Storing rides failed for %s", email)
            results.append(
                IngestionResult(
                    account=email,
                    new_rows=0,
                    error=f"{type(e).__name__}: {e}",
                    user_id=user.id,
                )
            )
            continue

        log.info(
            "%s: %d row(s) from Clipper, %d new, %d corrected; newest %s",
            email,
            stored.seen,
            stored.new,
            stored.updated,
            stored.newest or "none",
        )
        results.append(
            IngestionResult(
                account=email,
                new_rows=stored.new,
                user_id=user.id,
                seen_rows=stored.seen,
                newest=stored.newest,
            )
        )

    if not dry_run and any(r.error is None for r in results):
        failed = _rebuild()
        if failed:
            results.append(failed)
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
        default=30,
        help="Days to look back (default: 30)",
    )
    parser.add_argument("--output", default="downloads", help="Download directory")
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

    results = run_ingestion(
        days=args.days,
        output_dir=args.output,
        dry_run=args.dry_run,
        only=args.only,
    )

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

    log.info(
        "Done: %d account(s), %d new rows, %d failure(s)",
        len(results),
        total_new,
        failures,
    )

    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
