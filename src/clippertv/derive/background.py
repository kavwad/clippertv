"""Rebuild the derived tables soon, without holding up a web request.

On Modal, the dashboard hands the work to the ``rebuild`` function in
``modal_app.py``. Anywhere else nothing starts here, and the next ingest
rebuilds (run ``uv run clippertv-rebuild`` to see an upload locally).
"""

from __future__ import annotations

from clippertv.jobs import spawn

FUNCTION_NAME = "rebuild"


def request_rebuild() -> bool:
    """Start a rebuild in the background; False if none was started."""
    return spawn(FUNCTION_NAME)
