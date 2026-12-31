"""Start a user's first import as soon as they connect Clipper.

The same function catches up a user who reconnected: it reaches back to their
last successful fetch, however long ago that was.

On Modal, the dashboard hands the work to the ``first_import`` function in
``modal_app.py`` (a long job doesn't belong in a web request). Anywhere else
nothing starts here, and the next scheduled run imports the user, since a
never-fetched user's window reaches back to the start of Clipper's history.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from clippertv.jobs import spawn

if TYPE_CHECKING:
    from clippertv.data.models import User
    from clippertv.data.user_store import UserStore
    from clippertv.scheduler.service import IngestionResult

FUNCTION_NAME = "first_import"

# Clipper can answer a first import with nothing at all, then have the whole
# history hours later (seen 2026-12-29; why isn't known). For this long after an
# empty one it's asked for again within minutes, then at growing gaps; after
# that the daily ingest keeps asking.
KEEP_CHECKING = timedelta(days=1)
FIRST_GAP = timedelta(minutes=15)  # how often modal_app.py looks for who's due


def still_checking(user: User, now: datetime) -> bool:
    """Whether a rider's first import finished within ``KEEP_CHECKING``.

    ``now`` is naive UTC. Says nothing about whether it found any rides.
    """
    return user.news_from is not None and now - user.news_from < KEEP_CHECKING


def due_again(user: User, now: datetime) -> bool:
    """Whether it's time to ask again for a history that came back empty.

    Each wait is as long as all the time before it: 15 minutes, 30, 1 hour, 2.
    If Clipper failed or refused the last try, the morning run has the next.
    """
    if user.last_fetched_at is None or user.news_from is None:
        return False  # the first import hasn't finished
    if user.fetch_failures or user.needs_reauth or not still_checking(user, now):
        return False
    waited = max(FIRST_GAP, user.last_fetched_at - user.news_from)
    # A minute's slack: the check itself runs every 15 minutes, give or take.
    return now - user.last_fetched_at >= waited - timedelta(minutes=1)


def retry_empty_histories(store: UserStore, now: datetime) -> list[str]:
    """Start the import again for riders Clipper has sent nothing; their ids."""
    due = [
        user.id
        for user in store.get_all_users_with_credentials()
        if due_again(user, now) and not store.has_clipper_rides(user.id)
    ]
    return [user_id for user_id in due if request_first_import(user_id)]


def import_user(user_id: str, days: int) -> list[IngestionResult]:
    """Fetch what a user who just connected Clipper is missing (on Modal)."""
    from clippertv.data.user_store import UserStore
    from clippertv.scheduler.service import run_ingestion

    results = run_ingestion(
        days=days, user_id=user_id, trigger="first import", whole_gap=True
    )
    if not any(r.error for r in results):
        # After the rebuild, so the dashboard has the rides by then.
        UserStore.from_env().finish_catch_up(user_id)
    return results


def request_first_import(user_id: str) -> bool:
    """Start the user's first import in the background; False if not started."""
    return spawn(FUNCTION_NAME, user_id)
