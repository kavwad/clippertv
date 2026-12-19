"""Tests for the Database wrapper: per-thread connections and stream recovery."""

import threading

import libsql
import pytest

from clippertv.data.db import Database


class _FlakyConn:
    """Wraps a real connection; the next execute fails like a dropped stream."""

    def __init__(self) -> None:
        self.real = libsql.connect(":memory:")
        self.drop_next = False
        self.closed = False

    def execute(self, sql, params=()):
        if self.drop_next:
            self.drop_next = False
            raise ValueError("Hrana: `stream not found`")
        return self.real.execute(sql, params)

    def commit(self):
        self.real.commit()

    def rollback(self):
        self.real.rollback()

    def close(self):
        self.closed = True


def test_each_thread_gets_its_own_connection():
    opened = []

    def connect():
        conn = libsql.connect(":memory:")
        opened.append(conn)
        return conn

    db = Database(connect)
    main_conn = db.conn
    assert db.conn is main_conn

    seen = []
    t = threading.Thread(target=lambda: seen.append(db.conn))
    t.start()
    t.join()

    assert len(opened) == 2
    assert seen[0] is not main_conn


def test_lost_stream_reconnects_and_retries_a_clean_statement():
    conns: list[_FlakyConn] = []

    def connect():
        conns.append(_FlakyConn())
        return conns[-1]

    db = Database(connect)
    db.execute("SELECT 1")
    conns[0].drop_next = True

    assert db.execute("SELECT 2").fetchone()[0] == 2
    assert len(conns) == 2
    assert conns[0].closed


def test_lost_stream_with_pending_writes_is_not_retried():
    """Retrying would commit the last write without the ones lost with the
    stream, so the error must surface."""
    conns: list[_FlakyConn] = []

    def connect():
        conns.append(_FlakyConn())
        return conns[-1]

    db = Database(connect)
    db.execute("CREATE TABLE t (x INTEGER)")
    db.commit()
    db.execute("INSERT INTO t VALUES (1)")
    conns[0].drop_next = True

    with pytest.raises(ValueError, match="stream not found"):
        db.execute("INSERT INTO t VALUES (2)")
    assert len(conns) == 1


def test_other_errors_are_not_retried():
    conns: list[_FlakyConn] = []

    def connect():
        conns.append(_FlakyConn())
        return conns[-1]

    db = Database(connect)
    with pytest.raises(ValueError):
        db.execute("SELECT * FROM missing_table")
    assert len(conns) == 1


def test_transaction_commits_or_rolls_back():
    db = Database(lambda: libsql.connect(":memory:"))
    db.execute("CREATE TABLE t (x INTEGER)")
    db.commit()

    with db.transaction():
        db.execute("INSERT INTO t VALUES (1)")
    with pytest.raises(RuntimeError), db.transaction():
        db.execute("INSERT INTO t VALUES (2)")
        raise RuntimeError("boom")

    assert db.execute("SELECT x FROM t").fetchall() == [(1,)]


def test_failed_commit_leaves_a_working_connection():
    """A commit lost with the stream must not wedge the thread's connection."""
    conns: list[_FlakyConn] = []

    def connect():
        conns.append(_FlakyConn())
        return conns[-1]

    db = Database(connect)
    db.execute("CREATE TABLE t (x INTEGER)")

    def lost_commit():
        raise ValueError("stream not found")

    conns[0].commit = lost_commit
    with pytest.raises(ValueError):
        db.commit()
    assert db.execute("SELECT 1").fetchone()[0] == 1
    assert len(conns) == 2


def test_failed_write_rolls_back_earlier_uncommitted_writes():
    """A write that fails midway (e.g. a UNIQUE clash) must not leave earlier
    writes pending for the next request on this thread to commit."""
    db = Database(lambda: libsql.connect(":memory:"))
    db.execute("CREATE TABLE t (x INTEGER UNIQUE)")
    db.commit()
    db.execute("INSERT INTO t VALUES (1)")
    with pytest.raises(ValueError):
        db.execute("INSERT INTO t VALUES (1)")
    db.execute("INSERT INTO t VALUES (2)")
    db.commit()
    assert db.execute("SELECT x FROM t").fetchall() == [(2,)]


def test_lost_stream_while_dirty_reconnects_for_next_statement():
    conns: list[_FlakyConn] = []

    def connect():
        conns.append(_FlakyConn())
        return conns[-1]

    db = Database(connect)
    db.execute("CREATE TABLE t (x INTEGER)")
    conns[0].drop_next = True
    with pytest.raises(ValueError):
        db.execute("INSERT INTO t VALUES (1)")
    assert db.execute("SELECT 1").fetchone()[0] == 1
    assert len(conns) == 2
