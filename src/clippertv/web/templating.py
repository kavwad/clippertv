"""Shared Jinja2 setup for the web UI.

Static files are linked with a ``?v=`` fingerprint of the static folder, so
a deploy that changes CSS or JS gets fresh copies instead of browsers
pairing new HTML with a cached old stylesheet.
"""

from __future__ import annotations

import hashlib
from datetime import date
from pathlib import Path

from fastapi import Request
from fastapi.templating import Jinja2Templates

from clippertv.config import EnvConfig, config

WEB_DIR = Path(__file__).parent
STATIC_DIR = WEB_DIR / "static"


def static_fingerprint(static_dir: Path = STATIC_DIR) -> str:
    """Short hash of every file under the static folder, names and contents."""
    digest = hashlib.sha256()
    for path in sorted(p for p in static_dir.rglob("*") if p.is_file()):
        digest.update(path.relative_to(static_dir).as_posix().encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()[:10]


_ASSET_VERSION = static_fingerprint()


def static_url(name: str) -> str:
    """URL for a file in the static folder, fingerprinted for this deploy."""
    return f"/static/{name}?v={_ASSET_VERSION}"


def _current_user(request: Request) -> dict:
    """``current_user`` for every template: the signed-in User, or None.

    Set by the ``current_user`` dependency; pages that don't ask for it (the
    signed-out page, errors) render as signed out.
    """
    return {"current_user": getattr(request.state, "user", None)}


def short_date(iso_day: str) -> str:
    """'2026-12-12' -> 'Dec 12, 2026'."""
    day = date.fromisoformat(iso_day[:10])
    return f"{day:%b} {day.day}, {day.year}"


def make_templates() -> Jinja2Templates:
    """Templates with ``static()`` available for cache-busted asset URLs."""
    templates = Jinja2Templates(
        directory=WEB_DIR / "templates", context_processors=[_current_user]
    )
    # Jinja's globals are typed narrowly; any callable works at runtime.
    templates.env.globals["static"] = static_url  # ty: ignore[invalid-assignment]
    templates.env.filters["short_date"] = short_date
    # Link previews need absolute URLs.
    templates.env.globals["public_url"] = (  # ty: ignore[invalid-assignment]
        EnvConfig.APP_URL.rstrip("/")
    )
    templates.env.globals["preview"] = EnvConfig.PREVIEW  # ty: ignore[invalid-assignment]
    templates.env.globals["config_color"] = (  # ty: ignore[invalid-assignment]
        config.transit_categories.get_color
    )
    return templates
