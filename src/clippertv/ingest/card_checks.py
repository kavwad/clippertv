"""Which days of each card's ride history Clipper has answered for.

An empty download looks the same whether nobody rode or Clipper sent nothing
by mistake (seen 2026-12-29: a rider's whole history came back empty, then had
603 rides hours later). So ``card_checks`` keeps, per card, the days asked for
and whether anything came back. A day never asked for is a gap: a card added
to an account later, or an outage longer than a run reaches back. Days that came
back empty are asked for again: the next day, then twice more, weeks apart. Only
then is no rides believed, since Clipper can take days to load a card's history.

A download covers every card in an account, but each card is judged by its own
rides: one card's history can be there while another's is still loading.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, timedelta

from clippertv.data.db import Database, insert_rows, lock_for_writing

# Empty answers before no rides is taken as the truth.
BLANKS_BELIEVED = 4
# After this many empty answers, another one counts only this many days later...
_COUNTS_AFTER = {1: 1, 2: 7, 3: 7}
# ...and is asked for on purpose only this many. Runs ask for the last week every
# day and the last two months every Monday, so days without rides are normally
# settled by those and cost no extra requests.
_ASK_AFTER = {1: 1, 2: 14, 3: 14}

_DAY = timedelta(days=1)
_COLUMNS = ("account_number", "start_date", "end_date", "blanks", "last_blank")


@dataclass(frozen=True)
class Answer:
    """One download: the days asked for (inclusive), and which cards had rides."""

    start: date
    end: date
    cards: frozenset[str]


@dataclass(frozen=True)
class Check:
    """A run of days with the same standing."""

    start: date
    end: date
    blanks: int = 0
    last_blank: date | None = None

    def settled(self, today: date) -> bool:
        """Nothing left to ask, or not yet."""
        if self.last_blank is None:
            return True
        return (today - self.last_blank).days < _ASK_AFTER[self.blanks]


def _days(start: date, end: date) -> Iterable[date]:
    return (start + timedelta(days=n) for n in range((end - start).days + 1))


def has_rides(checks: Iterable[Check]) -> bool:
    """Whether Clipper has sent any of this card's rides since we kept track."""
    return any(c.blanks == 0 for c in checks)


def add_answers(
    checks: Iterable[Check],
    answers: Iterable[Answer],
    card: str,
    through: date,
    today: date,
) -> list[Check]:
    """A card's ``checks`` with new answers in, oldest first, neighbors joined.

    Days after ``through`` are left out: their rides may not be in yet.

    A card's first rides mean Clipper has now loaded its history, so its empty
    answers from earlier days say nothing: those days are as if never asked for.
    """
    checks, answers = list(checks), list(answers)
    if not has_rides(checks) and any(card in answer.cards for answer in answers):
        checks = [c for c in checks if c.last_blank == today]
    days = {d: (c.blanks, c.last_blank) for c in checks for d in _days(c.start, c.end)}
    for answer in answers:
        for day in _days(answer.start, min(answer.end, through)):
            blanks, last = days.get(day, (0, None))
            if card in answer.cards:
                days[day] = (0, None)
            elif day not in days:
                days[day] = (1, today)
            elif last and (today - last).days >= _COUNTS_AFTER[blanks]:
                believed = blanks + 1 == BLANKS_BELIEVED
                days[day] = (blanks + 1, None if believed else today)
    joined: list[Check] = []
    for day in sorted(days):
        blanks, last = days[day]
        if joined:
            before = joined[-1]
            if before.end + _DAY == day and (before.blanks, before.last_blank) == (
                blanks,
                last,
            ):
                joined[-1] = Check(before.start, day, blanks, last)
                continue
        joined.append(Check(day, day, blanks, last))
    return joined


def gaps(
    cards: Iterable[Sequence[Check]], first: date, through: date, today: date
) -> list[tuple[date, date]]:
    """Days from ``first`` to ``through`` still to ask for, for any of the
    cards, as (start, end) runs, oldest first."""
    missing: set[date] = set()
    for checks in cards:
        done = {d for c in checks if c.settled(today) for d in _days(c.start, c.end)}
        missing.update(d for d in _days(first, through) if d not in done)
    runs: list[tuple[date, date]] = []
    for day in sorted(missing):
        if runs and runs[-1][1] + _DAY == day:
            runs[-1] = (runs[-1][0], day)
        else:
            runs.append((day, day))
    return runs


def windows(
    runs: Iterable[tuple[date, date]], days: int, limit: int
) -> list[tuple[date, date]]:
    """The newest ``limit`` downloads, of at most ``days`` days, to fill gaps."""
    found: list[tuple[date, date]] = []
    for start, end in sorted(runs, reverse=True):
        while start <= end and len(found) < limit:
            cut = max(start, end - timedelta(days=days - 1))
            found.append((cut, end))
            end = cut - _DAY
    return found


def load_checks(db: Database, accounts: Sequence[str]) -> dict[str, list[Check]]:
    """Each card's checks, oldest first; an empty list for one with none."""
    checks: dict[str, list[Check]] = {account: [] for account in accounts}
    if not accounts:
        return checks
    marks = ", ".join("?" * len(checks))
    for account, start, end, blanks, last in db.execute(
        f"SELECT {', '.join(_COLUMNS)} FROM card_checks"
        f" WHERE account_number IN ({marks}) ORDER BY start_date",
        list(checks),
    ).fetchall():
        checks[account].append(
            Check(
                date.fromisoformat(start),
                date.fromisoformat(end),
                blanks,
                date.fromisoformat(last) if last else None,
            )
        )
    return checks


def record_answers(
    db: Database,
    accounts: Sequence[str],
    answers: Sequence[Answer],
    through: date,
    today: date,
) -> None:
    """Add an account's downloads to its cards' checks; writes only changes."""
    if not accounts or not answers:
        return
    with db.transaction():
        lock_for_writing(db, "card_checks")
        new_rows = []
        for account, old in load_checks(db, accounts).items():
            new = add_answers(old, answers, account, through, today)
            for check in set(old) - set(new):
                db.execute(
                    "DELETE FROM card_checks"
                    " WHERE account_number = ? AND start_date = ?",
                    [account, check.start.isoformat()],
                )
            new_rows += [
                (
                    account,
                    check.start.isoformat(),
                    check.end.isoformat(),
                    check.blanks,
                    check.last_blank.isoformat() if check.last_blank else None,
                )
                for check in new
                if check not in old
            ]
        insert_rows(db, "card_checks", _COLUMNS, new_rows)
