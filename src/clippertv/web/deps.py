"""Shared objects for the web routes, provided as FastAPI dependencies.

Routes take these with ``Depends(...)`` instead of reaching for module
globals, so tests swap them with ``app.dependency_overrides``.
"""

from __future__ import annotations

from functools import cache

from clippertv.config import EnvConfig
from clippertv.data.db import Database
from clippertv.data.http_reader import HttpReader
from clippertv.data.queries import QueryLayer
from clippertv.data.user_store import UserStore


@cache
def get_user_store() -> UserStore:
    return UserStore.from_env()


def get_db() -> Database:
    from clippertv.data.db import get_database

    return get_database()


def read_over_http() -> None:
    """Send the web app's reads over HTTP when the database is on Turso.

    Not for a local file, nor for the ingest: see ``http_reader.py``.
    """
    url, token = EnvConfig.TURSO_DATABASE_URL, EnvConfig.TURSO_AUTH_TOKEN
    if url and token and url.startswith(("libsql://", "https://")):
        get_db().reader = HttpReader(url, token)


@cache
def get_queries() -> QueryLayer:
    from clippertv.data.db import get_database

    return QueryLayer(get_database())
