"""Tests for the schema migration runner."""

import sqlite3
from pathlib import Path

import pytest

from clippertv.data.migrate import discover, migrate, pending


def _columns(conn, table: str) -> set[str]:
    return {row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}


def test_fresh_database_gets_every_migration():
    conn = sqlite3.connect(":memory:")
    applied = migrate(conn)
    assert [m.version for m in applied] == [m.version for m in discover()]
    assert "password_hash" not in _columns(conn, "users")
    assert conn.execute("SELECT COUNT(*) FROM category_rules").fetchone()[0] > 40


def test_runs_on_libsql_connection():
    """Production uses libsql, whose connection differs from sqlite3's."""
    import libsql

    conn = libsql.connect(":memory:")
    assert len(migrate(conn)) == len(discover())
    assert migrate(conn) == []
    assert "password_hash" not in _columns(conn, "users")


def test_second_run_is_a_no_op():
    conn = sqlite3.connect(":memory:")
    migrate(conn)
    assert migrate(conn) == []
    assert pending(conn) == []


def test_existing_production_schema_upgrades_in_place():
    """Production predates the runner: tables exist, rules are seeded and edited."""
    conn = sqlite3.connect(":memory:")
    baseline = discover()[0].path.read_text()
    conn.executescript(baseline)
    conn.execute(
        "INSERT INTO users (id, email, password_hash) VALUES ('u1', 'a@b.c', '')"
    )
    conn.execute(
        "INSERT INTO category_rules (operator, location, category)"
        " VALUES ('Muni', 'Custom', 'Muni Metro')"
    )
    conn.commit()

    migrate(conn)

    assert "password_hash" not in _columns(conn, "users")
    assert conn.execute("SELECT id FROM users").fetchall() == [("u1",)]
    # The seed leaves a populated rules table alone.
    assert conn.execute("SELECT COUNT(*) FROM category_rules").fetchone()[0] == 1


@pytest.mark.parametrize("driver", ["sqlite3", "libsql"])
def test_failed_migration_rolls_back_and_is_not_recorded(tmp_path: Path, driver):
    (tmp_path / "0001_ok.sql").write_text("CREATE TABLE a (x INTEGER);")
    (tmp_path / "0002_bad.sql").write_text(
        "CREATE TABLE b (x INTEGER);\nINSERT INTO missing VALUES (1);"
    )
    if driver == "libsql":
        import libsql

        conn = libsql.connect(":memory:")
    else:
        conn = sqlite3.connect(":memory:")
    with pytest.raises(Exception, match="missing"):
        migrate(conn, tmp_path)
    rows = conn.execute("SELECT version FROM schema_migrations").fetchall()
    versions = [r[0] for r in rows]
    assert versions == [1]
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master").fetchall()}
    assert "a" in tables and "b" not in tables


def test_python_migration_runs_up(tmp_path: Path):
    (tmp_path / "0001_py.py").write_text(
        "def up(conn):\n    conn.execute('CREATE TABLE p (x INTEGER)')\n"
    )
    conn = sqlite3.connect(":memory:")
    migrate(conn, tmp_path)
    assert conn.execute("SELECT COUNT(*) FROM p").fetchone()[0] == 0


def test_gap_in_versions_is_rejected(tmp_path: Path):
    (tmp_path / "0001_a.sql").write_text("SELECT 1;")
    (tmp_path / "0003_c.sql").write_text("SELECT 1;")
    with pytest.raises(ValueError, match="no gaps"):
        discover(tmp_path)
