"""Start a Modal function of the deployed app in the background.

The web app hands long work (a first import, a rebuild) to functions in
``modal_app.py``. They are found by app name, so this is the one place that
name lives. Off Modal, and in the read-only preview, nothing is started: the
preview's database refuses writes, and its app has no such functions, so a
lookup by the production name would start production's.
"""

from __future__ import annotations

from clippertv import logs
from clippertv.config import EnvConfig

APP_NAME = "clippertv"


def spawn(function_name: str, *args: object) -> bool:
    """Spawn ``function_name`` on the production app; False if not started."""
    if EnvConfig.PREVIEW:
        return False
    try:
        import modal
    except ImportError:
        return False
    if modal.is_local():
        return False
    try:
        modal.Function.from_name(APP_NAME, function_name).spawn(*args)
    except Exception as exc:
        # Callers fall back to the next scheduled run; their own work is stored.
        logs.annotate(spawn={"function": function_name, "started": False})
        logs.error("spawn.failed", exc, function=function_name)
        return False
    logs.annotate(spawn={"function": function_name, "started": True})
    return True
