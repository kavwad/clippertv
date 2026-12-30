"""Backups of the whole database, and putting one back.

Every night a Modal function (``backup`` in ``modal_app.py``) copies the
database into a private R2 bucket: ``run_backup``. A backup is one SQLite file,
gzipped, then encrypted with ``ENCRYPTION_KEY`` before it leaves the container,
so the bucket only ever holds ciphertext. Keep a copy of that key outside
Modal: without it the backups can't be read.

The bucket keeps each backup 30 days (a lifecycle rule) and won't let one be
changed or deleted for the first 29 (a lock rule). Nothing here deletes.

Putting one back takes two steps, so that nothing overwrites the live database:

    uv run modal run modal_restore.py --date 2026-12-19     # to ./backups
    uv run clippertv-restore backups/<file> --into libsql://<new-database>

The second refuses a database that already has tables. It also reads an
encrypted file downloaded from Cloudflare by hand, for when Modal is the
problem, and with ``--out`` writes a plain SQLite file to look things up in.
"""

from __future__ import annotations

import argparse
import contextlib
import gzip
import os
import sqlite3
import sys
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from cryptography.fernet import Fernet, InvalidToken

from clippertv import logs
from clippertv.data.db import Database, insert_rows

PREFIX = "clippertv/"
SUFFIX = ".db.gz.enc"

READ_TRIES = 3
RETRY_SECONDS = 30.0

_SQLITE_MAGIC = b"SQLite format 3\x00"

# A database without rows in these isn't ours, or something emptied it.
_NEVER_EMPTY = ("users", "clipper_cards", "raw_csv", "raw_statement", "raw_monthly")


class BackupError(Exception):
    """A backup that can't be trusted, or can't be read."""


# --- The copy ---------------------------------------------------------------


def _quoted(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _schema(conn: Any) -> list[tuple[str, str, str]]:
    """(type, name, sql) of everything we made, tables first.

    Indexes SQLite makes itself (for a PRIMARY KEY or UNIQUE) have no SQL, and
    ``sqlite_*`` / ``libsql_*`` tables are the engine's own.
    """
    rows = conn.execute(
        "SELECT type, name, sql FROM sqlite_master WHERE sql IS NOT NULL"
    ).fetchall()
    ours = [r for r in rows if not r[1].startswith(("sqlite_", "libsql_"))]
    return sorted(ours, key=lambda r: r[0] != "table")


def _read_table(conn: Any, name: str) -> tuple[list[str], list[tuple]]:
    cursor = conn.execute(f"SELECT * FROM {_quoted(name)} ORDER BY rowid")
    columns = [column[0] for column in cursor.description]
    return columns, cursor.fetchall()


def _has_sequences(conn: Any) -> bool:
    """Whether any table is AUTOINCREMENT, so the engine keeps its last number."""
    return bool(
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE name = 'sqlite_sequence'"
        ).fetchone()
    )


def copy_database(conn: Any) -> tuple[bytes, dict[str, int]]:
    """The database behind ``conn`` as an SQLite file, and each table's rows.

    Everything is read in one transaction, so the copy is of one moment even
    if a rider is uploading rides meanwhile. The copy is made in memory:
    riders' data isn't left on a disk in the clear.
    """
    counts: dict[str, int] = {}
    with contextlib.closing(sqlite3.connect(":memory:")) as copy:
        conn.execute("BEGIN")
        try:
            schema = _schema(conn)
            for kind, name, sql in schema:
                if kind != "table":
                    continue
                copy.execute(sql)
                columns, rows = _read_table(conn, name)
                marks = ", ".join("?" * len(columns))
                copy.executemany(f"INSERT INTO {_quoted(name)} VALUES ({marks})", rows)
                counts[name] = conn.execute(
                    f"SELECT COUNT(*) FROM {_quoted(name)}"
                ).fetchone()[0]
            if _has_sequences(conn):
                copy.execute("DELETE FROM sqlite_sequence")
                copy.executemany(
                    "INSERT INTO sqlite_sequence (name, seq) VALUES (?, ?)",
                    conn.execute("SELECT name, seq FROM sqlite_sequence").fetchall(),
                )
        finally:
            with contextlib.suppress(Exception):  # the connection may be gone
                conn.rollback()
        for kind, _, sql in schema:
            if kind != "table":
                copy.execute(sql)
        copy.commit()
        _check(copy, counts)
        return copy.serialize(), counts


def _check(copy: sqlite3.Connection, counts: dict[str, int]) -> None:
    """Refuse a copy that is damaged, short of rows or suspiciously empty."""
    problems = [r[0] for r in copy.execute("PRAGMA integrity_check") if r[0] != "ok"]
    for name, expected in counts.items():
        got = copy.execute(f"SELECT COUNT(*) FROM {_quoted(name)}").fetchone()[0]
        if got != expected:
            problems.append(f"{name}: {got} of {expected} rows")
    problems += [f"{name} is empty" for name in _NEVER_EMPTY if not counts.get(name)]
    if problems:
        raise BackupError("bad copy: " + "; ".join(problems[:10]))


def seal(database: bytes, key: str) -> bytes:
    """Gzip and encrypt an SQLite file."""
    return Fernet(key.encode()).encrypt(gzip.compress(database))


def unseal(sealed: bytes, key: str) -> bytes:
    """The SQLite file inside a backup."""
    try:
        database = gzip.decompress(Fernet(key.encode()).decrypt(sealed))
    except InvalidToken:
        raise BackupError(
            "can't decrypt this backup: it's damaged, or ENCRYPTION_KEY isn't the"
            " one it was made with"
        ) from None
    if not database.startswith(_SQLITE_MAGIC):
        raise BackupError("the backup doesn't hold an SQLite file")
    return database


# --- The bucket -------------------------------------------------------------


class Bucket:
    """The R2 bucket the backups are in, through its S3 API."""

    def __init__(self, client: Any, name: str) -> None:
        self._client = client
        self._name = name

    @classmethod
    def from_env(cls) -> Bucket:
        import boto3

        client = boto3.client(
            "s3",
            endpoint_url=(
                f"https://{os.environ['R2_ACCOUNT_ID']}.r2.cloudflarestorage.com"
            ),
            aws_access_key_id=os.environ["R2_ACCESS_KEY_ID"],
            aws_secret_access_key=os.environ["R2_SECRET_ACCESS_KEY"],
            region_name="auto",
        )
        return cls(client, os.environ["R2_BUCKET"])

    def put(self, key: str, body: bytes) -> None:
        self._client.put_object(Bucket=self._name, Key=key, Body=body)

    def get(self, key: str) -> bytes:
        return self._client.get_object(Bucket=self._name, Key=key)["Body"].read()

    def keys(self) -> list[str]:
        """Every backup's key, oldest first (they're named by time)."""
        pages = self._client.get_paginator("list_objects_v2").paginate(
            Bucket=self._name, Prefix=PREFIX
        )
        return sorted(o["Key"] for page in pages for o in page.get("Contents", []))


def key_for(when: datetime) -> str:
    """``clippertv/2026-12-19T140003Z.db.gz.enc``: UTC, so names sort by time."""
    return f"{PREFIX}{when.astimezone(UTC):%Y-%m-%dT%H%M%SZ}{SUFFIX}"


def pick(keys: list[str], date: str | None) -> str:
    """The last backup of a (UTC) day, or the newest one."""
    found = [k for k in keys if k.startswith(f"{PREFIX}{date or ''}")]
    if not found:
        have = f"{keys[0]} to {keys[-1]}" if keys else "none"
        raise BackupError(f"no backup for {date or 'any day'} (have: {have})")
    return found[-1]


def run_backup(
    connect: Callable[[], Any], bucket: Bucket, key: str, *, now: datetime | None = None
) -> str:
    """Back up the database and read the backup back. Returns its key."""
    with logs.event("backup") as ev:
        for attempt in range(1, READ_TRIES + 1):
            ev["attempts"] = attempt
            try:
                database, counts = copy_database(connect())
                break
            except Exception as e:
                # Turso drops connections now and then: not worth a page. A
                # copy that came out wrong is.
                if isinstance(e, BackupError) or attempt == READ_TRIES:
                    raise
                time.sleep(RETRY_SECONDS)
        sealed = seal(database, key)
        name = key_for(now or datetime.now(UTC))
        ev.update(
            key=name,
            tables=len(counts),
            rows=sum(counts.values()),
            database_bytes=len(database),
            backup_bytes=len(sealed),
        )
        bucket.put(name, sealed)
        # What matters is what can be got out again, so get it out.
        if unseal(bucket.get(name), key) != database:
            raise BackupError("the uploaded backup doesn't match the database")
        return name


# --- Putting one back -------------------------------------------------------


def open_copy(database: bytes) -> sqlite3.Connection:
    """An SQLite file's bytes as an open, in-memory database."""
    conn = sqlite3.connect(":memory:")
    conn.deserialize(database)
    return conn


def gone_since(older: bytes, newest: bytes) -> list[str]:
    """Ids of users in one backup who aren't in a newer one.

    Most likely they deleted their account in between, and restoring the older
    backup would bring their rides back.
    """

    def ids(database: bytes) -> set[str]:
        with contextlib.closing(open_copy(database)) as conn:
            return {row[0] for row in conn.execute("SELECT id FROM users")}

    return sorted(ids(older) - ids(newest))


def load(database: bytes, target: Any) -> dict[str, int]:
    """Copy a backup into the empty database behind ``target``, all or nothing."""
    counts: dict[str, int] = {}
    with contextlib.closing(open_copy(database)) as source:
        if existing := _schema(target):
            raise BackupError(
                f"the target already has {len(existing)} tables and indexes:"
                " restore into a new, empty database"
            )
        db = Database(lambda: target)
        with db.transaction():
            # A CREATE TABLE doesn't start a transaction by itself: without
            # this, a failure would leave tables behind.
            db.execute("BEGIN")
            schema = _schema(source)
            for kind, name, sql in schema:
                if kind == "table":
                    db.execute(sql)
                    columns, rows = _read_table(source, name)
                    quoted = [_quoted(c) for c in columns]
                    insert_rows(db, _quoted(name), quoted, rows)
                    counts[name] = len(rows)
            for kind, _, sql in schema:
                if kind != "table":
                    db.execute(sql)
            if _has_sequences(source):
                db.execute("DELETE FROM sqlite_sequence")
                insert_rows(
                    db,
                    "sqlite_sequence",
                    ["name", "seq"],
                    source.execute("SELECT name, seq FROM sqlite_sequence").fetchall(),
                )
        for name, expected in counts.items():
            got = target.execute(f"SELECT COUNT(*) FROM {_quoted(name)}").fetchone()[0]
            if got != expected:
                raise BackupError(f"{name}: {got} of {expected} rows arrived")
    return counts


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="clippertv-restore",
        description="Put a backup into a new database, or make it a plain SQLite file.",
    )
    parser.add_argument(
        "backup", type=Path, help="a backup, encrypted (needs ENCRYPTION_KEY) or not"
    )
    where = parser.add_mutually_exclusive_group(required=True)
    where.add_argument("--out", type=Path, help="write a plain SQLite file here")
    where.add_argument(
        "--into",
        metavar="URL",
        help="load into this empty Turso database (token in RESTORE_AUTH_TOKEN)",
    )
    args = parser.parse_args(argv)

    from dotenv import load_dotenv

    load_dotenv()
    try:
        database = args.backup.read_bytes()
        if not database.startswith(_SQLITE_MAGIC):
            database = unseal(database, os.environ.get("ENCRYPTION_KEY", ""))
        if args.out:
            write_private(args.out, database)
            print(f"wrote {args.out} (riders' data in the clear: delete it when done)")
            return 0
        import libsql

        token = os.environ.get("RESTORE_AUTH_TOKEN", "")
        target = libsql.connect(args.into, auth_token=token)  # ty: ignore[missing-attribute] no types
        counts = load(database, target)
    except (BackupError, OSError, ValueError) as e:
        print(f"not restored: {e}", file=sys.stderr)
        return 1
    print(f"restored {sum(counts.values())} rows in {len(counts)} tables")
    return 0


def write_private(path: Path, data: bytes) -> None:
    """Write a new file only this user can read; never over an existing one."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with os.fdopen(
        os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb"
    ) as f:
        f.write(data)


if __name__ == "__main__":
    sys.exit(main())
