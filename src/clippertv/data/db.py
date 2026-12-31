"""One way to talk to the database.

``Database`` wraps libsql connections for the web app's stores and queries
(the ingest job included). Every statement is a round trip to Turso, and one on
a new connection is two: opening it costs as much again. So open connections
are kept in a pool that every thread draws on, the last one used first. A
thread keeps a connection to itself only while it has uncommitted writes on it.
Reads come back with their rows already fetched, so a connection is free for
the next thread as soon as ``execute`` returns.

Turso drops a connection that sits idle: somewhere past 15 seconds the next
statement has to reconnect, or fails. Connections idle longer than
``MAX_IDLE`` are therefore not reused, and the web app's heartbeat
(``web/warm.py``) uses one often enough to keep it open. When one is lost
anyway, ``execute`` reconnects and retries once, but only when no uncommitted
writes are pending: those went down with the connection, and retrying the last
statement alone would quietly commit half of them.

``read_all`` runs several SELECTs in one round trip.

A failed statement or commit never leaves uncommitted writes behind for a later
request to commit by accident: they are rolled back (or the connection is
dropped, when it is gone) before the error is raised.
"""

from __future__ import annotations

import contextlib
import json
import re
import threading
import time
from collections import defaultdict
from collections.abc import Callable, Generator, Iterator, Sequence
from dataclasses import dataclass
from typing import Any

from clippertv import logs

# Seconds a connection may sit unused and still be trusted (see module doc).
MAX_IDLE = 20.0

_READ = re.compile(r"\s*(SELECT|PRAGMA)\b", re.I)
_CTE = re.compile(r"\s*WITH\b", re.I)
_WRITE_WORD = re.compile(r"\b(INSERT|UPDATE|DELETE|REPLACE)\b", re.I)


def _is_read(sql: str) -> bool:
    """Whether a statement can't write. A CTE (WITH ...) may, so it's searched."""
    return bool(_READ.match(sql)) or bool(
        _CTE.match(sql) and not _WRITE_WORD.search(sql)
    )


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
    """Turso had dropped the connection, so the statement never ran."""
    return isinstance(exc, ValueError) and "stream not found" in str(exc).lower()


def _is_connection_lost(exc: Exception) -> bool:
    """The connection is gone. Unless the stream was lost before it started
    (``_is_stream_lost``), the statement may or may not have run."""
    return _is_stream_lost(exc) or (
        isinstance(exc, ValueError) and "connection closed" in str(exc).lower()
    )


class Rows:
    """A read's rows, already fetched, with the cursor methods the app uses."""

    def __init__(self, rows: list[tuple]) -> None:
        self._rows = iter(rows)

    def fetchone(self) -> tuple | None:
        return next(self._rows, None)

    def fetchall(self) -> list[tuple]:
        return list(self._rows)

    def __iter__(self) -> Iterator[tuple]:
        return self._rows


class Database:
    """Pooled libsql connections with recovery from dropped ones."""

    def __init__(self, connect: Callable[[], Any]) -> None:
        self._connect = connect
        # Set by the web app: runs reads instead of a libsql connection
        # (``http_reader.py``), except a thread's own while it has writes pending.
        self.reader: Callable[[str, Sequence[Any]], list[tuple]] | None = None
        self._local = threading.local()
        self._idle: list[tuple[float, Any]] = []  # (when last used, connection)
        self._lock = threading.Lock()

    @property
    def _dirty(self) -> bool:
        """Whether this thread has uncommitted writes."""
        return getattr(self._local, "dirty", False)

    @property
    def conn(self) -> Any:
        """This thread's connection: the one it holds, a pooled one or a new one."""
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = self._local.conn = self._from_pool() or self._connect()
            self._local.dirty = False
        return conn

    def _from_pool(self) -> Any | None:
        """The connection used last, unless even that one has sat too long."""
        with self._lock:
            if self._idle and time.monotonic() - self._idle[-1][0] <= MAX_IDLE:
                return self._idle.pop()[1]
            stale, self._idle = self._idle, []
        for _, conn in stale:
            with contextlib.suppress(Exception):
                conn.close()
        return None

    def _release(self) -> None:
        """Give this thread's connection back to the pool."""
        conn = getattr(self._local, "conn", None)
        self._local.conn = None
        self._local.dirty = False
        if conn is not None:
            with self._lock:
                self._idle.append((time.monotonic(), conn))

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
        if _is_connection_lost(exc):
            self._drop_connection()
            return
        try:
            self.conn.rollback()
        except Exception:
            self._drop_connection()
        self._release()

    def _run(self, sql: str, params: Sequence[Any], *, read: bool) -> Any:
        with _counted():
            cursor = self.conn.execute(sql, params)
            return Rows(cursor.fetchall()) if read else cursor

    def execute(self, sql: str, params: Sequence[Any] = ()) -> Any:
        """Run one statement and return its rows (a read) or cursor (a write)."""
        read = _is_read(sql)
        if read and self.reader is not None and not self._dirty:
            with _counted():
                return Rows(self.reader(sql, params))
        try:
            try:
                result = self._run(sql, params, read=read)
            except Exception as exc:
                # A write that may have run isn't repeated.
                lost = _is_connection_lost(exc) if read else _is_stream_lost(exc)
                if not lost or self._dirty:
                    raise
                logs.incr("db.reconnects")
                self._drop_connection()
                result = self._run(sql, params, read=read)
        except Exception as exc:
            if not read or self._dirty or _is_connection_lost(exc):
                self._discard_pending(exc)
            else:
                self._release()
            raise
        if not read:
            self._local.dirty = True
        elif not self._dirty:
            self._release()
        return result

    def executemany(self, sql: str, rows: Sequence[Sequence[Any]]) -> Any:
        """Run ``sql`` once per row. A write: it waits for ``commit()``."""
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
        if not self._dirty:
            return
        try:
            with _counted():
                self.conn.commit()
        except Exception as exc:
            self._discard_pending(exc)
            raise
        self._release()

    def rollback(self) -> None:
        if not self._dirty:
            return
        try:
            self.conn.rollback()
        except Exception:
            self._drop_connection()
            raise
        self._release()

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
                from clippertv.data.turso_client import connect

                _database = Database(connect)
    return _database


@dataclass(frozen=True)
class Read[T]:
    """A SELECT whose rows can arrive together with others' (``read_all``).

    ``width`` is how many columns it returns; ``parse`` turns its rows into the
    answer. Rows come in no set order, whatever the SQL says: ``parse`` sorts.
    """

    sql: str
    params: Sequence[Any]
    width: int
    parse: Callable[[list[Any]], T]

    def run(self, db: Any) -> T:
        """This read alone."""
        return read_all(db, self)[0]


def read_all(db: Any, *reads: Read[Any]) -> list[Any]:
    """Answers to several reads, in one round trip to the database.

    Each SELECT becomes one column of a single row, its rows packed as JSON, so
    this is for small results of text, numbers and NULLs.
    """
    columns = []
    for i, read in enumerate(reads):
        names = ", ".join(f"c{n}" for n in range(read.width))
        columns.append(
            f"(SELECT json_group_array(json_array({names})) FROM"
            f" (WITH q{i}({names}) AS ({read.sql}) SELECT * FROM q{i}))"
        )
    params = [value for read in reads for value in read.params]
    row = db.execute(f"SELECT {', '.join(columns)}", params).fetchone()
    return [
        read.parse(json.loads(packed)) for read, packed in zip(reads, row, strict=True)
    ]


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
