"""Shared Jinja2 setup for the web UI.

Static files are linked with a ``?v=`` fingerprint of the static folder, so
a deploy that changes CSS or JS gets fresh copies instead of browsers
pairing new HTML with a cached old stylesheet.
"""

from __future__ import annotations

import hashlib
from datetime import UTC, date, datetime
from pathlib import Path

from fastapi import Request
from fastapi.templating import Jinja2Templates

from clippertv.config import LOCAL_TZ, EnvConfig, config

WEB_DIR = Path(__file__).parent
STATIC_DIR = WEB_DIR / "static"

# Every "Load more" list on the dashboard opens with this many rows, to keep
# the page short on phones; each "Load more" adds MORE_ROWS.
TABLE_ROWS = 8
MORE_ROWS = 25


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


def local_date(moment: datetime) -> date:
    """The Bay Area date of a UTC timestamp (naive ones are taken as UTC)."""
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(LOCAL_TZ).date()


def short_day(day: date) -> str:
    """'Dec 1'."""
    return f"{day:%b} {day.day}"


def short_date(iso_day: str) -> str:
    """'2026-12-12' -> 'Dec 12, 2026'."""
    day = date.fromisoformat(iso_day[:10])
    return f"{day:%b} {day.day}, {day.year}"


def month_name(period: str) -> str:
    """'2026-12' -> 'December'."""
    return f"{date.fromisoformat(f'{period}-01'):%B}"


_SHORT_AGENCY = {
    "San Francisco Bay Ferry": "SF Bay Ferry",
    "Golden Gate Transit": "Golden Gate",
    "Golden Gate Ferry": "GG Ferry",
    "Treasure Island Ferry": "TI Ferry",
    "County Connection": "County Conn.",
    "Sonoma County Transit": "Sonoma County",
    "Santa Rosa CityBus": "CityBus",
    "Tri Delta Transit": "Tri Delta",
    "Union City Transit": "Union City",
    "Petaluma Transit": "Petaluma",
    "Vacaville City Coach": "City Coach",
    "Dumbarton Express": "Dumbarton",
}


def agency_label(name: str) -> str:
    """Short badge label for long agency names on narrow screens."""
    return _SHORT_AGENCY.get(name, name)


def agency_color(name: str) -> str:
    """Color for an operator/agency name ("Muni" uses Muni Bus's red)."""
    key = "Muni Bus" if name == "Muni" else name
    if name in ("San Francisco Bay Ferry", "Ferry"):  # "Ferry": all three
        key = "SF Bay Ferry"
    return config.transit_categories.get_color(key)


def is_light_color(hex_color: str) -> bool:
    """True when dark ink reads better on ``hex_color`` (#RRGGBB)."""
    h = hex_color.lstrip("#")
    if len(h) != 6:
        return False
    try:
        r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    except ValueError:
        return False
    return (299 * r + 587 * g + 114 * b) / 1000 > 155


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
    templates.env.globals["month_name"] = month_name  # ty: ignore[invalid-assignment]
    templates.env.globals["table_rows"] = TABLE_ROWS  # ty: ignore[invalid-assignment]
    templates.env.globals["more_rows"] = MORE_ROWS  # ty: ignore[invalid-assignment]
    templates.env.globals["preview"] = EnvConfig.PREVIEW  # ty: ignore[invalid-assignment]
    templates.env.globals["config_color"] = (  # ty: ignore[invalid-assignment]
        config.transit_categories.get_color
    )
    templates.env.globals["agency_color"] = agency_color  # ty: ignore[invalid-assignment]
    templates.env.globals["agency_label"] = agency_label  # ty: ignore[invalid-assignment]
    templates.env.globals["is_light_color"] = is_light_color  # ty: ignore[invalid-assignment]
    return templates
