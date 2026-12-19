"""Shared objects for the web routes, provided as FastAPI dependencies.

Routes take these with ``Depends(...)`` instead of reaching for module
globals, so tests swap them with ``app.dependency_overrides``.
"""

from __future__ import annotations

from functools import cache

from clippertv.data.queries import QueryLayer
from clippertv.data.user_store import UserStore


@cache
def get_user_store() -> UserStore:
    return UserStore.from_env()


@cache
def get_queries() -> QueryLayer:
    from clippertv.data.db import get_database

    return QueryLayer(get_database())
