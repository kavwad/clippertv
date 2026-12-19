"""One-time backfill of history older than Clipper's ride CSV.

Two sources, each stored exactly as delivered:

- Clipper "Card Transaction History" PDFs, one row per printed transaction,
  into ``raw_statement``. Parsing a PDF needs pdfplumber (a dev dependency),
  so it is a separate step that writes the rows to a CSV; loading that CSV
  needs nothing extra and can run where the database credentials live.
- Monthly-statement rows as an older version of this app parsed them
  (``data_k.csv`` style), into ``raw_monthly``.

    clippertv-backfill parse-statement card.pdf -o card.csv
    clippertv-backfill statement card.csv --account 100000000002
    clippertv-backfill monthly data_k.csv --account 100000000002

In production, the loading runs as the `backfill` function in modal_app.py.

Loading is idempotent: rows already stored are skipped.
"""

from __future__ import annotations

import argparse
import csv
import logging
import re
import sys
from collections.abc import Sequence
from dataclasses import astuple, dataclass, fields
from datetime import datetime
from pathlib import Path

from clippertv.data.db import Database, insert_rows

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class StatementRow:
    """One printed row of a Card Transaction History PDF."""

    card_serial: str
    ts: str  # txn_datetime parsed to ISO 8601
    txn_datetime: str
    txn_type: str
    participant: str
    product: str
    location: str
    route: str
    txn_value: str
    remaining_value: str
    source_file: str


@dataclass(frozen=True)
class MonthlyRow:
    """One row of an old-app monthly-statement CSV."""

    ts: str
    txn_datetime: str
    txn_type: str
    location: str
    route: str
    product: str
    debit: str
    credit: str
    balance: str
    manual_category: str | None
    source_file: str
    source_row: int


_PDF_COLUMNS = [
    "txn_datetime",
    "txn_type",
    "participant",
    "product",
    "location",
    "route",
    "txn_value",
    "remaining_value",
]
_ROW_START = re.compile(r"^[A-Z][a-z]{2} \d{2}, \d{4}")
_SERIAL = re.compile(r"Card Serial Number:\s*(\d+)")


def _clean(cell: str | None) -> str:
    """Join a cell's wrapped lines with spaces."""
    return re.sub(r"\s*\n\s*", " ", cell or "").strip()


def _statement_ts(printed: str) -> str | None:
    """'Nov 05, 2021 05: 10:44 PM' -> '2021-11-05T17:10:44' (PDF text wraps)."""
    text = re.sub(r":\s+", ":", printed)
    try:
        return datetime.strptime(text, "%b %d, %Y %I:%M:%S %p").isoformat()
    except ValueError:
        return None


def parse_statement_pdf(path: str | Path) -> list[StatementRow]:
    """Read every transaction row of a Card Transaction History PDF.

    A row cut by a page break continues at the top of the next page's table
    without a date; its cells are joined back onto the row above.
    """
    import pdfplumber  # dev dependency, only needed here

    raw: list[list[str]] = []
    serial = None
    with pdfplumber.open(path) as pdf:
        for page in pdf.pages:
            if serial is None:
                m = _SERIAL.search(page.extract_text() or "")
                serial = m.group(1) if m else None
            for table in page.extract_tables():
                for cells in table:
                    cells = [(c or "") for c in cells][: len(_PDF_COLUMNS)]
                    if cells[0].startswith("Txn Date"):
                        continue
                    if _ROW_START.match(cells[0]):
                        raw.append(cells)
                    elif raw:
                        raw[-1] = [
                            (a + "\n" + b).strip("\n") if b else a
                            for a, b in zip(raw[-1], cells, strict=False)
                        ]
    if serial is None:
        raise ValueError(f"{path}: no card serial number found")

    rows = []
    for cells in raw:
        values = dict(zip(_PDF_COLUMNS, map(_clean, cells), strict=False))
        ts = _statement_ts(values["txn_datetime"])
        if ts is None:
            log.warning("Skipping a row with an unreadable date: %r", values)
            continue
        rows.append(
            StatementRow(
                card_serial=serial,
                ts=ts,
                source_file=Path(path).name,
                **{c: values.get(c, "") for c in _PDF_COLUMNS},
            )
        )
    return rows


def write_statement_csv(rows: Sequence[StatementRow], out: str | Path) -> None:
    names = [f.name for f in fields(StatementRow)]
    with open(out, "w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(names)
        writer.writerows(astuple(r) for r in rows)


def read_statement_csv(path: str | Path) -> list[StatementRow]:
    with open(path, newline="") as f:
        return [StatementRow(**row) for row in csv.DictReader(f)]


def read_monthly_csv(
    path: str | Path, source_file: str | None = None
) -> list[MonthlyRow]:
    """Read an old-app monthly-statement CSV, dropping the app's own columns.

    Its Category column was the old app's guess and is dropped, except on
    "Manual entry" rows, where it is the only record of what the ride was.
    """
    name = source_file or Path(path).name
    rows = []
    with open(path, newline="") as f:
        for i, row in enumerate(csv.DictReader(f)):
            printed = _clean(row.get("Transaction Date"))
            try:
                ts = datetime.fromisoformat(printed).isoformat()
            except ValueError:
                log.warning("Skipping row %d with an unreadable date: %r", i, printed)
                continue
            txn_type = _clean(row.get("Transaction Type"))
            rows.append(
                MonthlyRow(
                    ts=ts,
                    txn_datetime=printed,
                    txn_type=txn_type,
                    location=_clean(row.get("Location")),
                    route=_clean(row.get("Route")),
                    product=_clean(row.get("Product")),
                    debit=_clean(row.get("Debit")),
                    credit=_clean(row.get("Credit")),
                    balance=_clean(row.get("Balance")),
                    manual_category=(
                        _clean(row.get("Category")) or None
                        if txn_type == "Manual entry"
                        else None
                    ),
                    source_file=name,
                    source_row=i,
                )
            )
    return rows


def _count(db: Database, table: str, account: str) -> int:
    row = db.execute(
        f"SELECT COUNT(*) FROM {table} WHERE account_number = ?", [account]
    ).fetchone()
    return row[0]


def load_statement(db: Database, rows: Sequence[StatementRow], account: str) -> int:
    """Store statement rows for one card's account; return how many were new."""
    names = ["account_number"] + [f.name for f in fields(StatementRow)]
    with db.transaction():
        before = _count(db, "raw_statement", account)
        insert_rows(
            db,
            "raw_statement",
            names,
            [(account, *astuple(r)) for r in rows],
            verb="INSERT OR IGNORE",
        )
        return _count(db, "raw_statement", account) - before


def load_monthly(db: Database, rows: Sequence[MonthlyRow], account: str) -> int:
    """Store monthly-statement rows under one account; return how many were new."""
    names = ["account_number"] + [f.name for f in fields(MonthlyRow)]
    with db.transaction():
        before = _count(db, "raw_monthly", account)
        insert_rows(
            db,
            "raw_monthly",
            names,
            [(account, *astuple(r)) for r in rows],
            verb="INSERT OR IGNORE",
        )
        return _count(db, "raw_monthly", account) - before


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("parse-statement", help="PDF(s) -> statement rows CSV")
    p.add_argument("pdfs", nargs="+")
    p.add_argument("-o", "--output", required=True)

    for name, help_text in (
        ("statement", "load a statement rows CSV into raw_statement"),
        ("monthly", "load an old-app monthly-statement CSV into raw_monthly"),
    ):
        p = sub.add_parser(name, help=help_text)
        p.add_argument("file")
        p.add_argument("--account", required=True, help="account number to file under")
        p.add_argument("--name", help="source file name to record (default: basename)")

    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    if args.command == "parse-statement":
        rows = [r for pdf in args.pdfs for r in parse_statement_pdf(pdf)]
        write_statement_csv(rows, args.output)
        print(f"{len(rows)} rows -> {args.output}")
        return 0

    from clippertv.data.db import get_database

    db = get_database()
    if args.command == "statement":
        new = load_statement(db, read_statement_csv(args.file), args.account)
    else:
        new = load_monthly(db, read_monthly_csv(args.file, args.name), args.account)
    print(f"{new} new row(s) for {args.account}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
