"""The race under way, for the emails about who a rider is racing."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date

from clippertv.analytics.standings import (
    Standing,
    headline_period,
    live_month,
    standing,
)
from clippertv.data.models import ClipperCard, User
from clippertv.data.queries import QueryLayer
from clippertv.web.routes import transit_racers


@dataclass(frozen=True)
class RaceNow:
    """This month's race, or last month's in a month's first days."""

    period: str  # 'YYYY-MM'
    live: bool
    mine: int  # the rider's own transit rides
    standing: Standing | None  # None with nobody else in it yet
    names: Mapping[str, str]  # by user id, everyone's name in ``standing``


def race_now(
    user: User,
    people: Sequence[tuple[User, list[ClipperCard]]],
    ql: QueryLayer,
    today: date,
) -> RaceNow | None:
    """None unless the rider's own rides are up to date."""
    racers = transit_racers(user, list(people), ql, today)
    under_way = live_month(racers, today)
    me = next((r for r in racers if r.me), None)
    if me is None or under_way is None:
        return None
    period = headline_period(racers, under_way, today)
    race = standing(racers, period, today)
    racing = {row.name for row in race.rows} if race else set()
    ids = {r.id: r.name for r in racers if r.name in racing}
    return RaceNow(
        period=period,
        live=period == under_way,
        mine=me.total(period),
        standing=race,
        names={p.id: ids[p.id[:8]] for p, _ in people if p.id[:8] in ids},
    )
