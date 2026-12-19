"""Scheduled ingestion service.

Loads Clipper credentials from the users table, downloads recent
transactions, and ingests them. In production it is triggered by the
Modal cron in ``modal_app.py``; any other scheduler can call it too.
"""

from __future__ import annotations

import logging
import sys
from dataclasses import dataclass
from datetime import date, timedelta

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


@dataclass
class IngestionResult:
    account: str
    new_rows: int
    error: str | None = None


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
) -> list[IngestionResult]:
    """Download and ingest recent transactions for all users with credentials.

    Reads Clipper credentials from the users table. Each user corresponds
    to one Clipper account. Downloads all cards' transactions and auto-discovers
    new cards.

    Args:
        days: Number of days to look back.
        output_dir: Directory for downloaded CSVs.
        dry_run: If True, validate login only.

    Returns:
        Per-account results with row counts or errors.
    """
    store = _build_user_store()
    users = store.get_all_users_with_credentials()
    if not users:
        log.warning("No users with credentials in database")
        return []

    today = date.today()
    start_date = (today - timedelta(days=days)).isoformat()
    end_date = today.isoformat()

    results: list[IngestionResult] = []

    for user in users:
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
                )
            )
            continue

        email = creds["username"]
        password = creds["password"]
        log.info("Processing account: %s", email)

        session = ClipperSession()
        try:
            login(session, email, password)
            downloads = download_transactions(
                session, output_dir, start_date, end_date, dry_run
            )
        except (requests.RequestException, ClipperUnavailable) as e:
            # Clipper or the network failed, not the credentials: no re-login.
            log.error("Transient Clipper/network error for %s: %s", email, e)
            results.append(IngestionResult(account=email, new_rows=0, error=str(e)))
            continue
        except ClipperAuthError as e:
            log.error("Clipper turned away the login for %s: %s", email, e)
            try:
                store.set_needs_reauth(user.id, True)
            except Exception:
                log.exception("Failed to set needs_reauth for user %s", user.id)
            results.append(IngestionResult(account=email, new_rows=0, error=str(e)))
            continue
        except Exception as e:
            # Our own bug or a database error: fail this account loudly, but
            # don't tell the user their Clipper password stopped working.
            log.exception("Download failed for %s", email)
            results.append(
                IngestionResult(
                    account=email, new_rows=0, error=f"{type(e).__name__}: {e}"
                )
            )
            continue

        try:
            # Login + download succeeded, so the stored credentials are valid.
            # Clear any stale reauth flag left by a past transient failure.
            if user.needs_reauth:
                store.set_needs_reauth(user.id, False)
            if dry_run:
                results.append(IngestionResult(account=email, new_rows=0))
                continue
            stored = _store_downloads(store, user.id, downloads)
        except Exception as e:
            # A bad CSV or a database error fails this account, not the run.
            log.exception("Storing rides failed for %s", email)
            results.append(
                IngestionResult(
                    account=email, new_rows=0, error=f"{type(e).__name__}: {e}"
                )
            )
            continue

        log.info("%s: %d new ride(s), %d corrected", email, stored.new, stored.updated)
        results.append(IngestionResult(account=email, new_rows=stored.new))

    if not dry_run and any(r.error is None for r in results):
        failed = _rebuild()
        if failed:
            results.append(failed)
    return results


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
    )

    total_new = 0
    failures = 0
    for r in results:
        if r.error:
            failures += 1
            log.error("FAIL %s: %s", r.account, r.error)
        else:
            total_new += r.new_rows
            log.info("OK   %s: %d new rows", r.account, r.new_rows)

    log.info(
        "Done: %d account(s), %d new rows, %d failure(s)",
        len(results),
        total_new,
        failures,
    )

    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
