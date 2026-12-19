"""Start a user's first import as soon as they connect Clipper.

On Modal, the dashboard hands the work to the ``first_import`` function in
``modal_app.py`` (a long job doesn't belong in a web request). Anywhere else
nothing starts here, and the next scheduled run imports the user, since a
never-fetched user's window reaches back to the start of Clipper's history.
"""

from __future__ import annotations

import logging

log = logging.getLogger(__name__)

APP_NAME = "clippertv"
FUNCTION_NAME = "first_import"


def request_first_import(user_id: str) -> bool:
    """Start the user's first import in the background; False if not started."""
    try:
        import modal
    except ImportError:
        return False
    if modal.is_local():
        return False
    try:
        modal.Function.from_name(APP_NAME, FUNCTION_NAME).spawn(user_id)
    except Exception:
        # The daily run picks the user up instead; connecting still worked.
        log.exception("Could not start the first import for user %s", user_id)
        return False
    return True
