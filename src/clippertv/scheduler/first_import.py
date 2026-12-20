"""Start a user's first import as soon as they connect Clipper.

On Modal, the dashboard hands the work to the ``first_import`` function in
``modal_app.py`` (a long job doesn't belong in a web request). Anywhere else
nothing starts here, and the next scheduled run imports the user, since a
never-fetched user's window reaches back to the start of Clipper's history.
"""

from __future__ import annotations

from clippertv.jobs import spawn

FUNCTION_NAME = "first_import"


def request_first_import(user_id: str) -> bool:
    """Start the user's first import in the background; False if not started."""
    return spawn(FUNCTION_NAME, user_id)
