"""Schema migrations: numbered files in ``clippertv/data/migrations``, applied once.

Each file is ``NNNN_description.sql`` or ``NNNN_description.py`` (with an
``up(conn)`` function). Applied versions are recorded in ``schema_migrations``.
Every migration runs in its own transaction together with its record, so a
failure leaves the database at the previous version.

Run at deploy time (``modal run modal_migrate.py``) or locally with
``uv run clippertv-migrate``; the web app never changes the schema.
"""

from __future__ import annotations

import argparse
import importlib.util
import re
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

MIGRATIONS_DIR = Path(__file__).parent / "migrations"
_NAME = re.compile(r"^(\d{4})_[a-z0-9_]+\.(sql|py)$")


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    path: Path


def discover(directory: Path = MIGRATIONS_DIR) -> list[Migration]:
    """Return migrations sorted by version; reject gaps and duplicates."""
    found = []
    for path in directory.iterdir():
        m = _NAME.match(path.name)
        if m:
            found.append(Migration(int(m.group(1)), path.stem, path))
    found.sort(key=lambda mig: mig.version)
    versions = [mig.version for mig in found]
    if versions != list(range(1, len(found) + 1)):
        raise ValueError(f"Migration versions must run 1..N with no gaps: {versions}")
    return found


def _ensure_table(conn: Any) -> None:
    conn.execute(
        """CREATE TABLE IF NOT EXISTS schema_migrations (
               version     INTEGER PRIMARY KEY,
               name        TEXT NOT NULL,
               applied_at  TEXT NOT NULL
           )"""
    )
    conn.commit()


def applied_versions(conn: Any) -> set[int]:
    _ensure_table(conn)
    rows = conn.execute("SELECT version FROM schema_migrations").fetchall()
    return {row[0] for row in rows}


def _statements(sql: str) -> list[str]:
    """Split a migration file into statements (our files keep ';' out of strings)."""
    no_comments = "\n".join(
        line for line in sql.splitlines() if not line.lstrip().startswith("--")
    )
    return [s.strip() for s in no_comments.split(";") if s.strip()]


def _apply(conn: Any, mig: Migration) -> None:
    conn.execute("BEGIN")
    try:
        if mig.path.suffix == ".sql":
            for stmt in _statements(mig.path.read_text()):
                conn.execute(stmt)
        else:
            spec = importlib.util.spec_from_file_location(mig.name, mig.path)
            assert spec and spec.loader
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            module.up(conn)
        conn.execute(
            "INSERT INTO schema_migrations (version, name, applied_at)"
            " VALUES (?, ?, ?)",
            (mig.version, mig.name, datetime.now(UTC).isoformat()),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def pending(conn: Any, directory: Path = MIGRATIONS_DIR) -> list[Migration]:
    done = applied_versions(conn)
    return [mig for mig in discover(directory) if mig.version not in done]


def migrate(conn: Any, directory: Path = MIGRATIONS_DIR) -> list[Migration]:
    """Apply every pending migration in order. Returns the ones applied."""
    todo = pending(conn, directory)
    for mig in todo:
        _apply(conn, mig)
    return todo


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Apply pending schema migrations.")
    parser.add_argument(
        "--dry-run", action="store_true", help="list pending migrations only"
    )
    args = parser.parse_args(argv)

    from dotenv import load_dotenv

    from clippertv.data.turso_client import get_turso_client

    load_dotenv()

    conn = get_turso_client()
    todo = pending(conn)
    if args.dry_run:
        for mig in todo:
            print(f"pending  {mig.name}")
        print(f"{len(todo)} pending")
        return 0
    for mig in migrate(conn):
        print(f"applied  {mig.name}")
    print("schema up to date")
    return 0


if __name__ == "__main__":
    sys.exit(main())
