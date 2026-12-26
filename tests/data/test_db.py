"""Tests for the Database wrapper: pooled connections and stream recovery."""

import threading

import libsql
import pytest

from clippertv.data.db import Database, Read, lock_for_writing, read_all, sync_rows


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


def _connector(opened: list):
    def connect():
        opened.append(_FlakyConn())
        return opened[-1]

    return connect


def _in_thread(work) -> None:
    t = threading.Thread(target=work)
    t.start()
    t.join()


def test_threads_reuse_an_open_connection():
    opened: list[_FlakyConn] = []
    db = Database(_connector(opened))
    db.execute("SELECT 1")
    _in_thread(lambda: db.execute("SELECT 1"))
    assert len(opened) == 1


def test_uncommitted_writes_stay_with_their_thread():
    opened: list[_FlakyConn] = []
    db = Database(_connector(opened))
    db.execute("CREATE TABLE t (x)")
    _in_thread(lambda: db.execute("SELECT 1"))
    assert len(opened) == 2
    db.commit()
    db.execute("SELECT x FROM t")  # back in the pool, and used first
    assert len(opened) == 2


def test_a_connection_idle_too_long_is_replaced(monkeypatch):
    opened: list[_FlakyConn] = []
    db = Database(_connector(opened))
    db.execute("SELECT 1")
    monkeypatch.setattr("clippertv.data.db.MAX_IDLE", -1)
    db.execute("SELECT 1")
    assert len(opened) == 2
    assert opened[0].closed


def test_a_closed_connection_retries_reads_but_not_writes():
    """A write cut off midway may have run, so it isn't repeated."""

    class Closing(_FlakyConn):
        def execute(self, sql, params=()):
            if self.drop_next:
                self.drop_next = False
                raise ValueError("Hrana: `http error: `connection closed before")
            return super().execute(sql, params)

    opened: list[Closing] = []

    def connect():
        opened.append(Closing())
        return opened[-1]

    db = Database(connect)
    db.execute("SELECT 1")
    opened[-1].drop_next = True
    assert db.execute("SELECT 2").fetchone() == (2,)
    opened[-1].drop_next = True
    with pytest.raises(ValueError, match="connection closed"):
        db.execute("CREATE TABLE t (x)")
    assert db.execute("SELECT 3").fetchall() == [(3,)]


def test_a_cte_that_only_reads_holds_no_connection():
    opened: list[_FlakyConn] = []
    db = Database(_connector(opened))
    db.execute("WITH a(x) AS (VALUES (1)) SELECT x FROM a")
    _in_thread(lambda: db.execute("SELECT 1"))
    assert len(opened) == 1


def test_read_all_answers_several_reads_in_one_statement():
    opened: list[_FlakyConn] = []
    db = Database(_connector(opened))
    db.execute("CREATE TABLE t (name TEXT, n REAL)")
    db.execute("INSERT INTO t VALUES ('a \"quoted\" é', 1.25), (NULL, 0.1)")
    db.commit()
    rows, count, none = read_all(
        db,
        Read("SELECT name, n FROM t WHERE n > ?", [0], 2, lambda r: sorted(r, key=str)),
        Read(
            "WITH big AS (SELECT * FROM t WHERE n > ?) SELECT COUNT(*) FROM big",
            [1],
            1,
            lambda r: r[0][0],
        ),
        Read("SELECT name FROM t WHERE 0", [], 1, lambda r: r),
    )
    assert rows == [['a "quoted" é', 1.25], [None, 0.1]]
    assert (count, none) == (1, [])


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


def test_sync_rows_writes_only_the_difference():
    conn = libsql.connect(":memory:")
    db = Database(lambda: conn)
    db.execute("CREATE TABLE t (name TEXT, price REAL)")
    sync_rows(db, "t", ("name", "price"), [("a", 1), ("b", 2.5), ("b", 2.5)])
    ids = dict(db.execute("SELECT name, MIN(rowid) FROM t GROUP BY name").fetchall())

    # Nothing changed (1 is stored as 1.0): nothing written.
    same = [("b", 2.5), ("a", 1), ("b", 2.5)]
    assert sync_rows(db, "t", ("name", "price"), same) == 0

    # One "b" too many goes, "c" (with a NULL) is new, "a" keeps its row.
    want = [("a", 1), ("b", 2.5), ("c", None)]
    assert sync_rows(db, "t", ("name", "price"), want) == 2
    rows = db.execute("SELECT name, price FROM t ORDER BY name").fetchall()
    assert rows == want
    assert db.execute("SELECT rowid FROM t WHERE name = 'a'").fetchone()[0] == ids["a"]


def test_lock_for_writing_keeps_other_writers_out(tmp_path):
    path = str(tmp_path / "t.db")
    db = Database(lambda: libsql.connect(path))
    db.execute("CREATE TABLE t (x)")
    db.commit()
    other = libsql.connect(path, timeout=0.1)
    with db.transaction():
        lock_for_writing(db, "t")
        with pytest.raises(ValueError, match="locked"):
            other.execute("INSERT INTO t VALUES (1)")
