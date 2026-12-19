"""One way to talk to the database.

``Database`` wraps libsql connections for every caller (web routes, stores,
the ingest job). Each thread gets its own connection, so FastAPI's thread pool
can run requests side by side without sharing one connection between them.

Turso drops a connection's stream after it sits idle, and the next statement
fails with "stream not found". ``execute`` reconnects and retries once, but
only when no uncommitted writes are pending on that connection: those went
down with the stream, and retrying the last statement alone would quietly
commit half of them.
"""

from __future__ import annotations

import contextlib
import threading
from collections.abc import Callable, Generator, Sequence
from typing import Any

_READ_PREFIXES = ("SELECT", "PRAGMA", "WITH")


def _is_stream_lost(exc: Exception) -> bool:
    return isinstance(exc, ValueError) and "stream not found" in str(exc).lower()


class Database:
    """A per-thread libsql connection with stale-stream recovery."""

    def __init__(self, connect: Callable[[], Any]) -> None:
        self._connect = connect
        self._local = threading.local()

    @property
    def conn(self) -> Any:
        """This thread's connection, opened on first use."""
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = self._local.conn = self._connect()
            self._local.dirty = False
        return conn

    def _reconnect(self) -> None:
        conn = getattr(self._local, "conn", None)
        self._local.conn = None
        if conn is not None:
            with contextlib.suppress(Exception):
                conn.close()

    def execute(self, sql: str, params: Sequence[Any] = ()) -> Any:
        """Run one statement and return its cursor."""
        conn = self.conn
        try:
            cursor = conn.execute(sql, params)
        except Exception as exc:
            if not _is_stream_lost(exc) or self._local.dirty:
                raise
            self._reconnect()
            cursor = self.conn.execute(sql, params)
        if not sql.lstrip().upper().startswith(_READ_PREFIXES):
            self._local.dirty = True
        return cursor

    def executemany(self, sql: str, rows: Sequence[Sequence[Any]]) -> Any:
        cursor = self.conn.executemany(sql, rows)
        self._local.dirty = True
        return cursor

    def commit(self) -> None:
        """Commit this thread's pending writes. Never retried: see module doc."""
        self.conn.commit()
        self._local.dirty = False

    def rollback(self) -> None:
        try:
            self.conn.rollback()
        finally:
            self._local.dirty = False

    @contextlib.contextmanager
    def transaction(self) -> Generator[Database]:
        """Commit everything in the block together, or roll it all back."""
        try:
            yield self
        except BaseException:
            self.rollback()
            raise
        self.commit()


_database: Database | None = None
_database_lock = threading.Lock()


def get_database() -> Database:
    """The process-wide Database for the configured Turso database."""
    global _database
    if _database is None:
        with _database_lock:
            if _database is None:
                from clippertv.data.turso_client import (
                    _create_turso_client,
                    initialize_database,
                )

                initialize_database()
                _database = Database(_create_turso_client)
    return _database
