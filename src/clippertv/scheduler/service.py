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
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING

import requests

from clippertv import logs
from clippertv.config import LOCAL_TZ
from clippertv.ingest.card_checks import (
    Answer,
    gaps,
    has_rides,
    load_checks,
    record_answers,
    windows,
)
from clippertv.ingest.clipper import (
    ORDERS_START,
    ClipperAuthError,
    ClipperSession,
    ClipperUnavailable,
    fetch_card_type,
    iter_orders,
    iter_transactions,
    login,
    parse_csv,
    parse_orders,
)
from clippertv.ingest.pipeline import StoreResult, store_orders, store_rides

if TYPE_CHECKING:
    from clippertv.data.models import User
    from clippertv.data.user_store import UserStore

# A run reaches back at least ``days``, and further when the last successful
# fetch is older, so a missed day (or week) backfills on its own. Capped so a
# long-dead account doesn't ask Clipper for years of history every morning.
MAX_CATCHUP_DAYS = 65

# A user's first import (never fetched) reaches back to the start of Clipper's
# CSV history. Probed 2026-12-19: rides from Jan 1, 2023 on come back, every
# earlier window is empty, and the start is fixed rather than rolling.
HISTORY_START = date(2023, 1, 1)

# A first import that finds no rides at all isn't proof there are none: Clipper
# can send nothing for every month, then have years of rides hours later (seen
# 2026-12-29). So the whole history is asked for again on each run this many
# days, then only on the weekly run, until a ride turns up. The first day's
# extra tries are in first_import.py.
EMPTY_HISTORY_DAYS = 14

# Seconds (jittered) between one account's CSV chunks, to go easy on Clipper.
CHUNK_SPACING_SECONDS = 2.0

# A first import asks for about three months at a time (the newest month on its
# own): 17 requests back to 2023, instead of 48 by the month. A rider with
# 100 rides or more in three months takes a few more (clipper.ROW_CAP).
FIRST_IMPORT_CHUNK_DAYS = 91

# During a first import (newest month first), rebuild the derived tables after
# these chunks and then every ``REBUILD_EVERY`` chunks, so the dashboard fills
# in while the older months are still downloading. A rebuild takes seconds.
EARLY_REBUILDS = (1, 3)
REBUILD_EVERY = 3

# Stretches a first import may leave for later runs when Clipper fails them.
MAX_SKIPPED = 3

# After its regular fetch, a run asks for up to this many windows of history a
# card has no answer for (card_checks.py), newest first: back to 2023 in 3 runs.
GAP_WINDOWS = 6
GAP_WINDOW_DAYS = 92
# A card added this recently has its last three months asked for on every run
# until Clipper sends a ride of its, then its whole history at once (up to this
# many windows).
NEW_CARD_DAYS = 14
NEW_CARD_WINDOWS = 24
# The whole run spends at most about this long on gaps, so a slow Clipper can't
# keep the other riders' new rides, or the rebuild, from happening before Modal
# ends the job (an hour).
GAP_SECONDS = 900

# Order history unread for this long while rides keep coming needs a look.
ORDERS_STALE = timedelta(days=7)


class _StoreFailed(Exception):
    """Storing a downloaded chunk failed: our side, not Clipper's."""


# Clipper failures in a row before the user is asked to reconnect. Clipper's
# answers don't tell a wrong password from a dropped session, so one bad
# morning shouldn't put a banner on the dashboard.
REAUTH_AFTER_FAILURES = 3

# After the first pass, accounts that failed on Clipper's side get one more
# try this long after, so a short outage doesn't cost a day. Not when the first
# pass took this long already: Clipper is timing out, and Modal's hour is limited.
RETRY_AFTER_SECONDS = 120
RETRY_WITHIN_SECONDS = 1200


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
    new_orders: list[str] = field(default_factory=list)

    @property
    def first_sightings(self) -> list[str]:
        """'operator X' / 'pass Y' for each name seen for the first time."""
        return (
            [f"operator {o!r}" for o in self.new_operators]
            + [f"pass {p!r}" for p in self.new_passes]
            + [f"order {o!r}" for o in self.new_orders]
        )


def lookback_start(
    today: date, days: int, last_fetched: datetime | None, *, capped: bool = True
) -> date:
    """First day to download: ``days`` back, or back to the last fetch.

    Never fetched: all of Clipper's history, from ``HISTORY_START``. A long gap
    is cut to ``MAX_CATCHUP_DAYS`` unless ``capped`` is off.
    """
    start = today - timedelta(days=days)
    if last_fetched is None:
        start = min(start, HISTORY_START)
    else:
        # One day of overlap before the last fetch; TRIP ID dedup absorbs it.
        # Only this automatic extension is capped, never the requested window.
        catch_up = last_fetched.date() - timedelta(days=1)
        floor = today - timedelta(days=MAX_CATCHUP_DAYS) if capped else HISTORY_START
        start = min(start, max(catch_up, floor))
    return start


def _history_still_empty(store, user, today: date, days: int) -> bool:
    """Whether to ask for a fetched user's whole history again.

    True while Clipper has never sent them a ride: daily at first, then only
    on runs as long as the weekly one.
    """
    if user.last_fetched_at is None or user.news_from is None:
        return False
    recent = (today - user.news_from.date()).days <= EMPTY_HISTORY_DAYS
    if not recent and days < MAX_CATCHUP_DAYS:
        return False
    return not store.has_clipper_rides(user.id)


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
    for text in texts:
        _add(total, store_rides(get_database(), parse_csv(text)))
    if total.accounts and user_id:
        store.discover_and_sync_cards(user_id, total.accounts)
    return total


def _add(total: StoreResult, part: StoreResult) -> None:
    """Fold one chunk's StoreResult into a running total."""
    total.new += part.new
    total.updated += part.updated
    total.seen += part.seen
    for account, when in part.newest.items():
        if when > total.newest.get(account, ""):
            total.newest[account] = when
    total.accounts = sorted(set(total.accounts) | set(part.accounts))
    total.new_operators = sorted({*total.new_operators, *part.new_operators})
    total.new_passes = sorted({*total.new_passes, *part.new_passes})


def run_ingestion(
    *,
    days: int = 30,
    dry_run: bool = False,
    retry_flagged: bool = True,
    pause: float = 0.0,
    only: str | None = None,
    user_id: str | None = None,
    trigger: str = "cli",
    retry_after: float = RETRY_AFTER_SECONDS,
    chunk_pause: float = CHUNK_SPACING_SECONDS,
    whole_gap: bool = False,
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
        user_id: Run just this user (e.g. right after they connect Clipper).
            Raises ValueError if they have no stored credentials.
        trigger: What started the run, as logged (e.g. "daily", "manual").
        retry_after: Seconds before one more try for accounts that failed on
            Clipper's side (negative: no retry).
        chunk_pause: Seconds (jittered) between one account's CSV chunks.
        whole_gap: Reach back to the last successful fetch however long ago it
            was, past ``MAX_CATCHUP_DAYS`` (a rider who reconnected Clipper).

    Returns:
        Per-account results with row counts or errors.
    """
    args = (days, dry_run, retry_flagged, pause, only, user_id, retry_after)
    with logs.event(
        "ingest.run",
        trigger=trigger,
        days=days,
        dry_run=dry_run,
        retry_flagged=retry_flagged,
        # The email prefix itself stays out of the log; the user id goes in.
        only=bool(only or user_id),
    ) as ev:
        if dry_run:
            results = _run(*args, chunk_pause, whole_gap)
            _summarize(ev, results)
            return results
        run_id = _start_run(trigger, only)
        ev["run_id"] = run_id
        try:
            results = _run(*args, chunk_pause, whole_gap)
        except BaseException:
            _finish_run(run_id, [], crashed=True)
            raise
        _finish_run(run_id, results)
        _summarize(ev, results)
        return results


def _summarize(ev: logs.Event, results: list[IngestionResult]) -> None:
    """Put a run's totals on its event; an error if a failure needs a look.

    Each account's own detail is on its ``ingest.user`` event. A first-time
    Clipper hiccup (``transient``) retries tomorrow, so it isn't an error.
    """
    failures = [r for r in results if r.error]
    alarming = [r for r in failures if not r.transient]
    newest = [w for r in results for w in r.newest.values()]
    ev.update(
        accounts=len(results),
        rows={
            "seen": sum(r.seen_rows for r in results),
            "new": sum(r.new_rows for r in results),
        },
        newest_ride=max(newest, default=None),
        failures=len(failures),
        failed_user_ids=[r.user_id or r.account for r in failures],
        first_sightings=sorted({f for r in results for f in r.first_sightings}),
    )
    if alarming:
        ev.fail(
            f"{len(alarming)} account(s) failed",
            errors=[r.error for r in alarming],
        )


def _run(
    days: int,
    dry_run: bool,
    retry_flagged: bool,
    pause: float,
    only: str | None,
    user_id: str | None,
    retry_after: float,
    chunk_pause: float,
    whole_gap: bool = False,
) -> list[IngestionResult]:
    store = _build_user_store()
    users = store.get_all_users_with_credentials()
    if user_id:
        users = [u for u in users if u.id == user_id]
        if not users:
            raise ValueError(f"user {user_id} has no Clipper credentials")
        retry_flagged = True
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
        # Clipper has turned these logins away for days. Don't keep trying
        # a password that may be wrong; the weekly run retries.
        logs.annotate(skipped_needs_reauth=[u.id for u in users if u.needs_reauth])
        users = [u for u in users if not u.needs_reauth]
    logs.annotate(users=len(users))
    if not users:
        return []

    # Newest riders first: they're the ones waiting for history, and the time
    # for that is limited (GAP_SECONDS).
    users = sorted(users, key=lambda u: u.created_at, reverse=True)
    today = date.today()
    began = time.monotonic()
    gap_time = _GapTime(GAP_SECONDS)
    by_user: dict[str, IngestionResult] = {}
    for i, user in enumerate(users):
        if i and pause:
            # Space logins out so several accounts don't hit Clipper at once.
            time.sleep(random.uniform(pause / 2, pause * 1.5))
        by_user[user.id] = _fetch_user(
            store,
            user,
            today,
            days,
            dry_run,
            chunk_pause=chunk_pause,
            whole_gap=whole_gap,
            gap_time=gap_time,
        )

    # One more try for accounts Clipper or the network let down. A second
    # failure isn't counted again: one bad morning is one failure.
    retry = [u for u in users if by_user[u.id].retryable]
    quick = time.monotonic() - began < RETRY_WITHIN_SECONDS
    if retry and retry_after >= 0 and quick:
        logs.annotate(retried_user_ids=[u.id for u in retry])
        time.sleep(retry_after)
        for user in retry:
            again = _fetch_user(
                store,
                user,
                today,
                days,
                dry_run,
                count=False,
                chunk_pause=chunk_pause,
                whole_gap=whole_gap,
                gap_time=gap_time,
            )
            # Keep the first outcome only if Clipper failed the same way
            # again; success, or a different kind of error (our parse, the
            # database, a refused login), is the run's real result.
            if not again.retryable:
                by_user[user.id] = again

    results = [by_user[u.id] for u in users]
    # A first import that failed partway still stored its newer months.
    if not dry_run and any(r.error is None or r.seen_rows for r in results):
        failed = _rebuild()
        if failed:
            results.append(failed)
    return results


def _fetch_user(
    store,
    user,
    today: date,
    days: int,
    dry_run: bool,
    *,
    count: bool = True,
    chunk_pause: float = 0.0,
    whole_gap: bool = False,
    gap_time: _GapTime,
) -> IngestionResult:
    """Log in as one user, download their recent rides and store them.

    Clipper's own failures count toward the user's failure streak (with
    ``count``); a refused login can lead to a reconnect request. Emits one
    ``ingest.user`` event for the attempt.
    """
    with logs.event(
        "ingest.user", user_id=user.id, attempt=1 if count else 2, dry_run=dry_run
    ) as ev:
        result = _fetch(
            store, user, today, days, dry_run, count, chunk_pause, whole_gap, gap_time
        )
        ev.update(
            rows={"seen": result.seen_rows, "new": result.new_rows},
            newest_by_card={a[-4:]: w for a, w in sorted(result.newest.items())},
            first_sightings=result.first_sightings,
        )
        if result.error and "error" in ev:
            ev["error"].update(retryable=result.retryable, transient=result.transient)
        return result


def _fetch(
    store,
    user,
    today: date,
    days: int,
    dry_run: bool,
    count: bool,
    chunk_pause: float,
    whole_gap: bool,
    gap_time: _GapTime,
) -> IngestionResult:
    result = IngestionResult(account=user.id, new_rows=0, user_id=user.id)

    def failed(
        error: str, *, auth: bool | None, exc: BaseException | None = None
    ) -> IngestionResult:
        result.error = error
        # auth: Clipper refused the login. False: Clipper or the network.
        # None: our bug or the database, not Clipper's, so not counted.
        kind = {True: "auth", False: "clipper", None: "ours"}[auth]
        logs.fail(exc or error, kind=kind)
        if auth is None:
            return result
        result.retryable = not auth
        if count:
            try:
                streak = store.record_fetch_failure(
                    user.id, flag_reauth_at=REAUTH_AFTER_FAILURES if auth else None
                )
            except Exception as e:
                logs.annotate(record_failure_error=f"{type(e).__name__}: {e}")
                streak = 0
            logs.annotate(failure_streak=streak)
            result.transient = streak == 1
        return result

    def still_connected() -> bool:
        # The run's user list was read at its start; since then the user may
        # have deleted their account or disconnected Clipper.
        fresh = store.get_user_by_id(user.id)
        return fresh is not None and bool(fresh.credentials_encrypted)

    if not still_connected():
        logs.annotate(skipped="disconnected before the fetch")
        return result

    creds = store.decrypt_user_credentials(user)
    if not creds:
        # Counted as a failure, so a rotated ENCRYPTION_KEY fails the run's
        # health check instead of reporting "0 failure(s)".
        return failed("could not decrypt stored credentials", auth=None)

    # The Clipper email stays out of logs and ingest_runs: they use the user id.
    email = creds["username"]
    result.account = email
    still_empty = _history_still_empty(store, user, today, days)
    first = user.last_fetched_at is None or still_empty
    start = lookback_start(
        today, days, None if first else user.last_fetched_at, capped=not whole_gap
    ).isoformat()
    logs.annotate(
        first_import=first,
        history_still_empty=still_empty,
        window={"start": start, "end": today.isoformat()},
        last_fetched_at=user.last_fetched_at,
    )

    # Each chunk is stored as it arrives. A first import goes newest month
    # first and rebuilds along the way, so a new user's dashboard fills in
    # from the present backwards while the rest downloads.
    stored = StoreResult()
    answers: list[Answer] = []
    skipped: list[str] = []
    answered_since_skip = False

    def keep(start: date, end: date, text: str) -> None:
        nonlocal answered_since_skip
        answered_since_skip = True
        note(start, end, text)

    def skip_failed(start: date, end: date, exc: Exception) -> bool:
        # One stretch Clipper can't serve would otherwise stop a first import at
        # the same place every time. It stays a gap, asked for from the next run
        # on. Two in a row, or the newest month, means Clipper is down.
        nonlocal answered_since_skip
        if not first or not answered_since_skip or len(skipped) == MAX_SKIPPED:
            return False
        answered_since_skip = False
        skipped.append(f"{start} to {end}: {type(exc).__name__}: {exc}")
        return True

    note = _answers_into(answers)
    session = ClipperSession()
    try:
        began = time.perf_counter()
        login(session, email, creds["password"])
        logs.annotate(login_ms=round((time.perf_counter() - began) * 1000))
        if dry_run:
            return result
        if session.cards is not None:
            # Before any rides, so a card shows up even if none have come yet.
            store.sync_listed_cards(user.id, session.cards)
        chunks = iter_transactions(
            session,
            start,
            today.isoformat(),
            pause=chunk_pause,
            newest_first=first,
            chunk_days=FIRST_IMPORT_CHUNK_DAYS if first else 30,
            on_answer=keep,
            # Only if we'd know to come back for it.
            skip_failed=skip_failed if session.cards else None,
        )
        for n, text in enumerate(chunks, start=1):
            if not still_connected():
                logs.annotate(skipped="disconnected mid-fetch", chunks_stored=n - 1)
                return result
            try:
                _add(stored, _store_downloads(store, user.id, [text]))
            except Exception as e:
                raise _StoreFailed(f"{type(e).__name__}: {e}") from e
            _record_answers(session, answers, today)
            result.seen_rows = stored.seen
            if first and (n in EARLY_REBUILDS or n % REBUILD_EVERY == 0):
                _rebuild()
        # What's left came back empty, so the check above hasn't run for it.
        if answers and still_connected():
            _record_answers(session, answers, today)
        if skipped:
            logs.annotate(skipped_windows=skipped)
    except _StoreFailed as e:
        # A bad CSV or a database error fails this account, not the run.
        return failed(str(e), auth=None, exc=e.__cause__ or e)
    except ClipperAuthError as e:
        return failed(str(e), auth=True)
    except (requests.RequestException, ClipperUnavailable) as e:
        # Clipper or the network failed, not the credentials.
        return failed(str(e), auth=False)
    except Exception as e:
        return failed(f"{type(e).__name__}: {e}", auth=None, exc=e)

    try:
        # Login, download and store succeeded: the data is current as of
        # now, and any reauth flag left by past failures is stale.
        store.record_fetch_success(user.id, datetime.now(UTC))
    except Exception as e:
        return failed(f"{type(e).__name__}: {e}", auth=None, exc=e)

    if not first and not whole_gap and still_connected():
        # Not when a rider is waiting on this run (whole_gap).
        found = _fill_gaps(
            store, user, session, today, days, chunk_pause, still_connected, gap_time
        )
        _add(stored, found)
    if still_connected():
        _read_card_types(store, user, session, again=days >= MAX_CATCHUP_DAYS)
        result.new_orders = _read_orders(
            store, user, session, today, days, chunk_pause, still_connected
        )
    logs.annotate(updated_rows=stored.updated, cards=len(stored.accounts))
    result.new_rows = stored.new
    result.seen_rows = stored.seen
    result.newest = stored.newest
    result.new_operators = stored.new_operators
    result.new_passes = stored.new_passes
    return result


@dataclass
class _GapTime:
    """Seconds a run has left for filling gaps, over all its riders."""

    left: float


def _answers_into(answers: list[Answer]) -> Callable[[date, date, str], None]:
    """An ``on_answer`` that keeps each window and the cards with rides in it."""

    def keep(start: date, end: date, text: str) -> None:
        try:
            cards = frozenset(ride.account_number for ride in parse_csv(text))
        except ValueError:
            return  # storing it says what's wrong
        answers.append(Answer(start, end, cards))

    return keep


def _last_full_day() -> date:
    """Yesterday in the Bay Area: today's rides aren't all in yet."""
    return datetime.now(LOCAL_TZ).date() - timedelta(days=1)


def _record_answers(
    session: ClipperSession, answers: list[Answer], today: date
) -> None:
    """Note which days Clipper just answered for, and empty the list.

    Only once their rides are stored. The rides matter more than this note, so
    a failure is logged and the days are simply asked for again.
    """
    from clippertv.data.db import get_database

    accounts = [c.account_number for c in session.cards or ()]
    if not accounts or not answers:
        return
    try:
        record_answers(get_database(), accounts, answers, _last_full_day(), today)
    except Exception as e:
        logs.annotate(card_checks_error=f"{type(e).__name__}: {e}")
    answers.clear()


def _fill_gaps(
    store: UserStore,
    user: User,
    session: ClipperSession,
    today: date,
    days: int,
    pause: float,
    still_connected: Callable[[], bool],
    gap_time: _GapTime,
) -> StoreResult:
    """Ask for days a card has no answer for, or too few empty ones to believe.

    The recent rides are already in, so a failure doesn't fail the fetch: what
    wasn't answered is still a gap on the next run. One window failing doesn't
    stop the others, or a range Clipper can't serve would block all before it.
    Two in a row do: then it's Clipper, not the range.
    """
    from clippertv.data.db import get_database

    found = StoreResult()
    accounts = [c.account_number for c in session.cards or ()]
    if not accounts:
        return found
    errors: list[str] = []
    asked = failed_in_a_row = 0

    def ask(start: date, end: date) -> bool:
        """Download and store one window; False if there's no point going on."""
        nonlocal asked, failed_in_a_row
        if gap_time.left <= 0 or failed_in_a_row == 2:
            return False
        asked += 1
        began = time.monotonic()
        if pause:
            time.sleep(random.uniform(pause / 2, pause * 1.5))
        answers: list[Answer] = []
        try:
            for text in iter_transactions(
                session,
                start.isoformat(),
                end.isoformat(),
                pause=pause,
                chunk_days=GAP_WINDOW_DAYS,
                on_answer=_answers_into(answers),
            ):
                if not still_connected():
                    return False
                _add(found, _store_downloads(store, user.id, [text]))
                _record_answers(session, answers, today)
            if answers:  # empty ones, which the check above hasn't run for
                if not still_connected():
                    return False
                _record_answers(session, answers, today)
            failed_in_a_row = 0
        except ClipperAuthError as e:
            errors.append(f"{type(e).__name__}: {e}")
            return False  # the session is gone: the rest would fail too
        except Exception as e:
            errors.append(f"{type(e).__name__}: {e}")
            failed_in_a_row += 1
        finally:
            gap_time.left -= time.monotonic() - began
        return True

    through = _last_full_day()
    limit = GAP_WINDOWS
    try:
        new = {
            c.account_number
            for c in store.get_user_clipper_cards(user.id, include_hidden=True)
            if c.account_number in accounts
            and (today - c.created_at.date()).days <= NEW_CARD_DAYS
        }
        checks = load_checks(get_database(), accounts)
        if any(not has_rides(checks[account]) for account in new):
            # Clipper can take hours or days to load a card just added.
            if not ask(through - timedelta(days=GAP_WINDOW_DAYS - 1), through):
                return found
            checks = load_checks(get_database(), accounts)
        if any(has_rides(checks[account]) for account in new):
            limit = NEW_CARD_WINDOWS
        missing = gaps(checks.values(), HISTORY_START, through, today)
    except Exception as e:
        logs.annotate(gaps={"errors": [*errors, f"{type(e).__name__}: {e}"]})
        return found
    for start, end in windows(missing, GAP_WINDOW_DAYS, limit):
        if not ask(start, end):
            break
    settled_in = user.news_from and (today - user.news_from.date()).days > 7
    if errors and settled_in and days >= MAX_CATCHUP_DAYS:
        # On the weekly run only: a stretch that keeps failing needs a look.
        logs.error("history gap can't be filled", user_id=user.id, errors=errors)
    if missing:
        logs.annotate(
            gaps={
                "days": sum((end - start).days + 1 for start, end in missing),
                "windows_asked": asked,
                "new_rides": found.new,
                "errors": errors,
            }
        )
    return found


def _read_card_types(
    store: UserStore, user: User, session: ClipperSession, *, again: bool
) -> None:
    """Ask Clipper what type each card is, once; ``again`` re-reads them all,
    since a card can change (a youth card's rider turns 19).

    Nothing a rider sees waits on this, so a failure is only noted.
    """
    try:
        listed = {c.account_number for c in session.cards or ()}
        for card in store.get_user_clipper_cards(user.id, include_hidden=True):
            if card.account_number not in listed or (card.card_type and not again):
                continue
            kind = fetch_card_type(session, card.account_number)
            logs.incr("card_types.read" if kind else "card_types.unreadable")
            if kind and kind != card.card_type:
                store.set_card_type(card.id, kind)
    except Exception as e:
        logs.annotate(card_types_error=f"{type(e).__name__}: {e}")


def _read_orders(
    store: UserStore,
    user: User,
    session: ClipperSession,
    today: date,
    days: int,
    pause: float,
    still_connected: Callable[[], bool],
) -> list[str]:
    """Store what the rider bought since their orders were last read.

    Returns passes and refunds never seen before. The rides are already in, so
    a failure doesn't fail the fetch: the next run reaches back to the last
    read. Only one that goes on for ``ORDERS_STALE`` is an error.
    """
    from clippertv.data.db import get_database

    last = user.orders_fetched_at
    start = ORDERS_START
    if last is not None:
        back = min(last.date() - timedelta(days=1), today - timedelta(days=days))
        start = max(start, back)
    sightings: list[str] = []
    names = [c.nickname for c in session.cards or [] if c.nickname]
    try:
        for text in iter_orders(
            session, start.isoformat(), today.isoformat(), pause=pause
        ):
            if not still_connected():
                return sightings
            stored = store_orders(get_database(), parse_orders(text), names)
            logs.incr("orders.seen", stored.seen)
            logs.incr("orders.new", stored.new)
            sightings += stored.first_sightings
        store.record_orders_fetched(user.id, datetime.now(UTC))
    except Exception as e:
        logs.annotate(orders_error=f"{type(e).__name__}: {e}")
        now = datetime.now(UTC).replace(tzinfo=None)
        if last is not None and now - last > ORDERS_STALE:
            logs.error(
                "orders unread for a week", user_id=user.id, error=type(e).__name__
            )
    return sightings


def ingest_files(paths: list[str]) -> list[IngestionResult]:
    """Store ride-history CSVs saved from clippercard.com, then rebuild.

    For history the scheduled fetch can't reach. Cards new to the database
    aren't added (a file doesn't say whose they are); connect the account in
    Settings for that. Logged in ingest_runs like any run.
    """
    with logs.event("ingest.run", trigger="file", files=len(paths)) as ev:
        run_id = _start_run("file", None)
        ev["run_id"] = run_id
        try:
            results = _store_files(paths)
        except BaseException:
            _finish_run(run_id, [], crashed=True)
            raise
        _finish_run(run_id, results)
        _summarize(ev, results)
        return results


def _store_files(paths: list[str]) -> list[IngestionResult]:
    results = []
    for path in paths:
        with open(path) as f:
            stored = _store_downloads(None, None, [f.read()])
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
    except Exception as e:
        logs.annotate(run_log_error=f"{type(e).__name__}: {e}")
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
    except Exception as e:
        logs.annotate(run_log_error=f"{type(e).__name__}: {e}")


REBUILD_TRIES = 2
REBUILD_RETRY_SECONDS = 30


def _rebuild() -> IngestionResult | None:
    """Rebuild the derived tables from everything stored; a failure, if any."""
    from clippertv.data.db import get_database
    from clippertv.derive.rebuild import rebuild

    # A bank-card upload can start a rebuild of its own at the same moment;
    # if the two collide, the second try runs after the other has finished.
    for attempt in range(REBUILD_TRIES):
        try:
            rebuild(get_database())
            return None
        except Exception as e:
            # The rebuild's own event has the traceback.
            if attempt + 1 == REBUILD_TRIES:
                return IngestionResult(
                    account="(rebuild)", new_rows=0, error=f"{type(e).__name__}: {e}"
                )
            time.sleep(REBUILD_RETRY_SECONDS)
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

    logs.configure("ingest", level=logging.DEBUG if args.verbose else logging.INFO)

    if args.file and args.dry_run:
        parser.error("--dry-run only checks logins; it can't be used with --file")
    if args.file:
        results = ingest_files(args.file)
    else:
        results = run_ingestion(days=args.days, dry_run=args.dry_run, only=args.only)
    # Each account's outcome, and the run's totals, are in the events above.
    return 1 if any(r.error for r in results) else 0


if __name__ == "__main__":
    sys.exit(main())
