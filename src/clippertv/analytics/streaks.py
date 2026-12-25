"""The streak a rider is on now: days, or weeks, in a row with a ride."""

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


def current_streak(days: Iterable[date], unit: str, through: date) -> Streak | None:
    """The run of ``unit`` still going as of ``through``, if it's long enough.

    ``days`` are the dates with a ride and ``through`` the last day the
    rider's data covers. The day or week under way, and any whose rides may
    not have reached Clipper yet, can't end a streak.
    """
    ridden = sorted(set(days), reverse=True)
    if not ridden:
        return None
    step = 7 if unit == "weeks" else 1
    first, length = ridden[0], 1
    # The day or week after the last one ridden, once it's over and settled.
    missed = _start(ridden[0], unit) + timedelta(days=2 * step - 1)
    if missed <= through - timedelta(days=LATE_DAYS):
        return None
    for day in ridden[1:]:
        gap = (_start(first, unit) - _start(day, unit)).days
        if gap > step:
            break
        length += gap // step
        first = day
    if length < MIN_LENGTH:
        return None
    return Streak(unit, first, ridden[0], length)


def headline_streak(days: Iterable[date], through: date) -> Streak | None:
    """The one to show off: a week or more of days, else weeks, else days."""
    days = list(days)
    by_day = current_streak(days, "days", through)
    if by_day and by_day.length >= 7:
        return by_day
    return current_streak(days, "weeks", through) or by_day


def _start(day: date, unit: str) -> date:
    """The day itself, or the Sunday its week starts on."""
    if unit == "weeks":
        return day - timedelta(days=(day.weekday() + 1) % 7)
    return day
