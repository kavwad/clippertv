"""Streaks: days, or weeks, in a row with a ride."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, timedelta

MIN_LENGTH = 3  # shorter runs aren't a streak worth showing
# Clipper can post a ride a day or two late, so a day without one only ends a
# streak once it's this many days behind the last day the data covers.
LATE_DAYS = 2


@dataclass(frozen=True)
class Streak:
    unit: str  # "days" or "weeks" (Sunday to Saturday)
    first: date  # the first day with a ride
    last: date  # the latest one
    length: int

    @property
    def key(self) -> str:
        """Its share image (see share/build.py)."""
        return f"streak:{self.unit}"


def _runs(days: Iterable[date], unit: str) -> list[Streak]:
    """Every run of days or weeks in a row with a ride, oldest first."""
    step = 7 if unit == "weeks" else 1
    runs: list[Streak] = []
    for day in sorted(set(days)):
        run = runs[-1] if runs else None
        gap = (_start(day, unit) - _start(run.last, unit)).days if run else None
        if run and gap is not None and gap <= step:
            length = run.length + gap // step
            runs[-1] = Streak(unit, run.first, day, length)
        else:
            runs.append(Streak(unit, day, day, 1))
    return runs


def current_streak(days: Iterable[date], unit: str, through: date) -> Streak | None:
    """The run of ``unit`` still going as of ``through``, if it's long enough.

    ``days`` are the dates with a ride and ``through`` the last day the
    rider's data covers. The day or week under way, and any whose rides may
    not have reached Clipper yet, can't end a streak.
    """
    runs = _runs(days, unit)
    if not runs or runs[-1].length < MIN_LENGTH:
        return None
    # The day or week after the last one ridden, once it's over and settled.
    step = 7 if unit == "weeks" else 1
    missed = _start(runs[-1].last, unit) + timedelta(days=2 * step - 1)
    return runs[-1] if missed > through - timedelta(days=LATE_DAYS) else None


def best_streak(days: Iterable[date], unit: str) -> Streak | None:
    """The longest run of ``unit`` ever, the latest if tied."""
    best = max(_runs(days, unit), key=lambda r: (r.length, r.last), default=None)
    return best if best and best.length >= MIN_LENGTH else None


def headline_streaks(
    days: Iterable[date], through: date
) -> tuple[Streak | None, Streak | None]:
    """The streak to show, and the best one of its kind.

    Days whenever there's a day streak going, weeks only when there isn't.
    With neither, just the best run of days.
    """
    days = list(days)
    now = current_streak(days, "days", through) or current_streak(
        days, "weeks", through
    )
    return now, best_streak(days, now.unit if now else "days")


def _start(day: date, unit: str) -> date:
    """The day itself, or the Sunday its week starts on."""
    if unit == "weeks":
        return day - timedelta(days=(day.weekday() + 1) % 7)
    return day
