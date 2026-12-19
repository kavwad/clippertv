"""Rebuild the derived tables soon, without holding up a web request.

On Modal, the dashboard hands the work to the ``rebuild`` function in
``modal_app.py``. Anywhere else nothing starts here, and the next ingest
rebuilds (run ``uv run clippertv-rebuild`` to see an upload locally).
"""

from __future__ import annotations

import logging

log = logging.getLogger(__name__)

APP_NAME = "clippertv"
FUNCTION_NAME = "rebuild"


def request_rebuild() -> bool:
    """Start a rebuild in the background; False if none was started."""
    try:
        import modal
    except ImportError:
        return False
    if modal.is_local():
        return False
    try:
        modal.Function.from_name(APP_NAME, FUNCTION_NAME).spawn()
    except Exception:
        # The next daily ingest rebuilds instead; the upload is stored.
        log.exception("Could not start a rebuild")
        return False
    return True
