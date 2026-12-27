"""The nightly backup, and putting one back."""

import sqlite3
from datetime import UTC, datetime

import libsql
import pytest

from clippertv import paging
from clippertv.auth.crypto import CredentialEncryption
from clippertv.data import backup
from clippertv.data.backup import BackupError
from clippertv.data.migrate import discover, migrate

KEY = CredentialEncryption.generate_key()
NOW = datetime(2026, 12, 19, 14, 0, 3, tzinfo=UTC)
NAME = "clippertv/2026-12-19T140003Z.db.gz.enc"


class FakeBucket(backup.Bucket):
    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}

    def put(self, key, body):
        self.objects[key] = body

    def get(self, key):
        return self.objects[key]

    def keys(self):
        return sorted(self.objects)


@pytest.fixture
def live():
    """A database with something in every table that may never be empty."""
    conn = libsql.connect(":memory:")
    migrate(conn)
    for user in ("ana", "ben"):
        conn.execute(
            "INSERT INTO users (id, email, name) VALUES (?, ?, ?)",
            (user, f"{user}@example.com", "Zoë; O'Neil" if user == "ana" else None),
        )
        conn.execute(
            "INSERT INTO clipper_cards (id, user_id, account_number, card_name)"
            " VALUES (?, ?, ?, 'Card')",
            (f"c-{user}", user, f"acct-{user}"),
        )
    for table in ("raw_csv", "raw_statement", "raw_monthly"):
        _fill(conn, table)
    conn.commit()
    return conn


def _fill(conn, table: str) -> None:
    """One row with a value in every column that needs one."""
    info = conn.execute(f"PRAGMA table_info({table})").fetchall()
    needed = [(c[1], c[2]) for c in info if c[3] or c[5]]
    values = tuple(1 if "INT" in t or t == "REAL" else "x" for _, t in needed)
    conn.execute(
        f"INSERT INTO {table} ({', '.join(n for n, _ in needed)})"
        f" VALUES ({', '.join('?' * len(needed))})",
        values,
    )


@pytest.fixture
def pages(monkeypatch):
    sent: list[dict] = []
    monkeypatch.setattr(paging, "page", lambda line, **_: sent.append(line))
    monkeypatch.setattr(backup, "RETRY_SECONDS", 0)
    return sent


def _contents(conn) -> dict:
    names = [
        r[0]
        for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name"
        ).fetchall()
    ]
    return {n: conn.execute(f"SELECT * FROM {n}").fetchall() for n in names}


def _schema(conn) -> list:
    return sorted(
        conn.execute(
            "SELECT type, name, sql FROM sqlite_master WHERE sql IS NOT NULL"
        ).fetchall()
    )


def test_backup_then_restore_gives_the_same_database(live, pages):
    bucket = FakeBucket()
    name = backup.run_backup(lambda: live, bucket, KEY, now=NOW)

    assert name == NAME
    restored = libsql.connect(":memory:")
    backup.load(backup.unseal(bucket.get(name), KEY), restored)

    assert _contents(restored) == _contents(live)
    assert _schema(restored) == _schema(live)
    assert len(_contents(restored)["schema_migrations"]) == len(discover())
    assert pages == []


def test_the_bucket_never_sees_riders_data(live):
    bucket = FakeBucket()
    sealed = bucket.get(backup.run_backup(lambda: live, bucket, KEY, now=NOW))
    assert b"example.com" not in sealed
    assert b"SQLite" not in sealed
    with pytest.raises(BackupError, match="ENCRYPTION_KEY"):
        backup.unseal(sealed, CredentialEncryption.generate_key())


def test_an_emptied_database_fails_the_backup_and_pages(live, pages):
    live.execute("DELETE FROM raw_monthly")
    live.commit()
    bucket = FakeBucket()
    with pytest.raises(BackupError, match="raw_monthly is empty"):
        backup.run_backup(lambda: live, bucket, KEY)
    assert bucket.objects == {}
    assert [p["event"] for p in pages] == ["backup"]


def test_an_upload_that_comes_back_different_fails(live, pages):
    class Lossy(FakeBucket):
        def get(self, key):
            return self.objects[key][:-20]

    with pytest.raises(BackupError):
        backup.run_backup(lambda: live, Lossy(), KEY)
    assert len(pages) == 1


def test_a_dropped_connection_is_tried_again_without_a_page(live, pages):
    tries = []

    def connect():
        tries.append(1)
        if len(tries) == 1:
            raise ValueError("connection closed")
        return live

    backup.run_backup(connect, FakeBucket(), KEY)
    assert len(tries) == 2
    assert pages == []


def test_restore_refuses_a_database_with_tables(live):
    database, _ = backup.copy_database(live)
    before = _contents(live)
    with pytest.raises(BackupError, match="new, empty database"):
        backup.load(database, live)
    assert _contents(live) == before


def test_pick_takes_the_days_last_backup_or_the_newest():
    keys = [
        "clippertv/2026-12-18T140000Z.db.gz.enc",
        "clippertv/2026-12-19T140000Z.db.gz.enc",
        "clippertv/2026-12-19T200000Z.db.gz.enc",
        "clippertv/2026-12-20T140000Z.db.gz.enc",
    ]
    assert backup.pick(keys, "2026-12-19") == keys[2]
    assert backup.pick(keys, None) == keys[3]
    with pytest.raises(BackupError, match="no backup for 2026-12-01"):
        backup.pick(keys, "2026-12-01")


def test_gone_since_names_accounts_deleted_after_a_backup(live):
    older, _ = backup.copy_database(live)
    live.execute("DELETE FROM users WHERE id = 'ben'")
    live.commit()
    newest, _ = backup.copy_database(live)
    assert backup.gone_since(older, newest) == ["ben"]


def test_cli_decrypts_a_downloaded_backup(live, tmp_path, monkeypatch, capsys):
    bucket = FakeBucket()
    sealed = tmp_path / "downloaded.enc"
    sealed.write_bytes(bucket.get(backup.run_backup(lambda: live, bucket, KEY)))
    out = tmp_path / "plain.db"
    monkeypatch.setenv("ENCRYPTION_KEY", KEY)

    assert backup.main([str(sealed), "--out", str(out)]) == 0
    assert out.stat().st_mode & 0o077 == 0
    assert sqlite3.connect(out).execute("SELECT COUNT(*) FROM users").fetchone() == (2,)
    # Never over a file that's there.
    assert backup.main([str(sealed), "--out", str(out)]) == 1
    assert "not restored" in capsys.readouterr().err


def test_a_restore_that_fails_partway_leaves_the_target_empty(live):
    database, _ = backup.copy_database(live)

    class FailsLate:
        """A target whose connection gives out once the tables are in."""

        def __init__(self) -> None:
            self.conn = libsql.connect(":memory:")
            self.broken = True

        def execute(self, sql, params=()):
            if self.broken and sql.startswith("CREATE INDEX"):
                raise ValueError("no")
            return self.conn.execute(sql, params)

        def __getattr__(self, name):
            return getattr(self.conn, name)

    target = FailsLate()
    with pytest.raises(ValueError, match="no"):
        backup.load(database, target)
    assert _schema(target) == []
    # So it can simply be tried again.
    target.broken = False
    assert backup.load(database, target)["users"] == 2
