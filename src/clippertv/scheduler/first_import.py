"""Start a user's first import as soon as they connect Clipper.

The same function catches up a user who reconnected: it reaches back to their
last successful fetch, however long ago that was.

On Modal, the dashboard hands the work to the ``first_import`` function in
``modal_app.py`` (a long job doesn't belong in a web request). Anywhere else
nothing starts here, and the next scheduled run imports the user, since a
never-fetched user's window reaches back to the start of Clipper's history.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from clippertv.jobs import spawn

if TYPE_CHECKING:
    from clippertv.scheduler.service import IngestionResult

FUNCTION_NAME = "first_import"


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
