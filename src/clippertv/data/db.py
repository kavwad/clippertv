"""One way to talk to the database.

``Database`` wraps libsql connections for the web app's stores and queries
(the ingest job included).
Each thread gets its own connection, so FastAPI's thread pool can run requests
side by side without sharing one connection between them.

Turso drops a connection's stream after it sits idle, and the next statement
fails with "stream not found". ``execute`` reconnects and retries once, but
only when no uncommitted writes are pending on that connection: those went
down with the stream, and retrying the last statement alone would quietly
commit half of them.

A failed statement or commit never leaves its thread's connection holding
uncommitted writes, so a later request on that thread can't commit them by
accident: the pending writes are rolled back (or the connection is dropped,
when the stream is gone) before the error is raised.
"""

from __future__ import annotations

import contextlib
import threading
import time
from collections import defaultdict
from collections.abc import Callable, Generator, Sequence
from typing import Any

from clippertv import logs

# Statements that can't write. A CTE (WITH ...) may write, so it counts as one.
_READ_PREFIXES = ("SELECT", "PRAGMA")


@contextlib.contextmanager
def _counted() -> Generator[None]:
    """Count a statement (a round trip to Turso) and its time on the open event."""
    start = time.perf_counter()
    try:
        yield
    finally:
        logs.incr("db.statements")
        logs.incr("db.ms", (time.perf_counter() - start) * 1000)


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

    def _drop_connection(self) -> None:
        """Forget this thread's connection; the next use opens a new one."""
        conn = getattr(self._local, "conn", None)
        self._local.conn = None
        self._local.dirty = False
        if conn is not None:
            with contextlib.suppress(Exception):
                conn.close()

    def _discard_pending(self, exc: Exception) -> None:
        """After a failure, leave no uncommitted writes on this connection."""
        if _is_stream_lost(exc):
            self._drop_connection()
            return
        try:
            self.conn.rollback()
        except Exception:
            self._drop_connection()
        self._local.dirty = False

    def execute(self, sql: str, params: Sequence[Any] = ()) -> Any:
        """Run one statement and return its cursor."""
        writes = not sql.lstrip().upper().startswith(_READ_PREFIXES)
        try:
            try:
                with _counted():
                    cursor = self.conn.execute(sql, params)
            except Exception as exc:
                if not _is_stream_lost(exc) or self._local.dirty:
                    raise
                logs.incr("db.reconnects")
                self._drop_connection()
                with _counted():
                    cursor = self.conn.execute(sql, params)
        except Exception as exc:
            if writes or self._local.dirty:
                self._discard_pending(exc)
            elif _is_stream_lost(exc):
                self._drop_connection()
            raise
        if writes:
            self._local.dirty = True
        return cursor

    def executemany(self, sql: str, rows: Sequence[Sequence[Any]]) -> Any:
        try:
            with _counted():
                cursor = self.conn.executemany(sql, rows)
        except Exception as exc:
            self._discard_pending(exc)
            raise
        self._local.dirty = True
        return cursor

    def commit(self) -> None:
        """Commit this thread's pending writes. Never retried: see module doc."""
        try:
            with _counted():
                self.conn.commit()
        except Exception as exc:
            self._discard_pending(exc)
            raise
        self._local.dirty = False

    def rollback(self) -> None:
        try:
            self.conn.rollback()
        except Exception:
            self._drop_connection()
            raise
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
                from clippertv.data.turso_client import _create_turso_client

                _database = Database(_create_turso_client)
    return _database


def insert_rows(
    db: Database,
    table: str,
    columns: Sequence[str],
    rows: Sequence[Sequence[Any]],
    *,
    verb: str = "INSERT",
    chunk: int = 100,
) -> None:
    """Insert many rows with multi-row VALUES, ``chunk`` rows per statement.

    One statement per row would be one round trip per row to Turso. ``table``
    and ``columns`` are our own identifiers, never user input.
    """
    cols = ", ".join(columns)
    one = "(" + ", ".join("?" * len(columns)) + ")"
    for i in range(0, len(rows), chunk):
        part = rows[i : i + chunk]
        params = [value for row in part for value in row]
        db.execute(
            f"{verb} INTO {table} ({cols}) VALUES {', '.join([one] * len(part))}",
            params,
        )


def sync_rows(
    db: Database,
    table: str,
    columns: Sequence[str],
    rows: Sequence[Sequence[Any]],
    *,
    chunk: int = 500,
) -> int:
    """Make ``table`` hold exactly ``rows``, writing only what differs.

    Turso bills every row written, so rows already there are left alone. A
    changed row is deleted and inserted again. Call it inside a transaction
    that already holds the write lock (``lock_for_writing``): another writer
    between the read and the writes could leave rows doubled. Returns how many
    rows were deleted plus inserted.
    """
    stored: dict[tuple[Any, ...], list[int]] = defaultdict(list)
    for rowid, *values in db.execute(
        f"SELECT rowid, {', '.join(columns)} FROM {table}"
    ).fetchall():
        stored[tuple(values)].append(rowid)
    missing = []
    for row in rows:
        same = stored.get(tuple(row))
        if same:
            same.pop()
        else:
            missing.append(row)
    stale = [rowid for rowids in stored.values() for rowid in rowids]
    for i in range(0, len(stale), chunk):
        part = stale[i : i + chunk]
        marks = ", ".join("?" * len(part))
        db.execute(f"DELETE FROM {table} WHERE rowid IN ({marks})", part)
    insert_rows(db, table, columns, missing)
    return len(stale) + len(missing)


def lock_for_writing(db: Database, table: str) -> None:
    """Take the write lock now, without writing a row.

    A transaction starts at its first write, not at a SELECT, so without this
    another writer could slip in between a read and the writes based on it.
    """
    db.execute(f"DELETE FROM {table} WHERE 0")
