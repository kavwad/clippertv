"""A rider's month, worked out for the monthly email.

No station names or ride times in it: an email gets forwarded and read over
shoulders, and a usual pair of stations can give away home and work.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta

from clippertv.analytics.news import News, latest_news
from clippertv.analytics.recap import Recap, Top, most_ridden, open_years
from clippertv.analytics.routes import summarize
from clippertv.analytics.standings import Standing
from clippertv.analytics.streaks import best_streak
from clippertv.data.models import ClipperCard, User
from clippertv.data.queries import QueryLayer
from clippertv.data.user_store import UserStore
from clippertv.derive.modes import LYFT_BIKE
from clippertv.web.recap import load_recap
from clippertv.web.routes import period_places
from clippertv.web.templating import local_date

MAX_NEWS = 3
# News that's fine in an email: no stations, no days, no passing friends.
NEWS_KINDS = ("system:", "line:", "month:", "rides:", "streak:")


@dataclass(frozen=True)
class Month:
    period: str  # 'YYYY-MM'
    rides: int  # transit, or Lyft Bike with ``bikes_only``
    bikes_only: bool
    spent: int
    before: int | None  # rides the month before, if that's worth comparing
    top: Top | None
    bikes: int  # Lyft Bike rides beside ``rides``
    news: Sequence[tuple[str, str]]  # (what, which)
    record: bool  # their busiest yet
    race: Standing | None
    waiting_on: Sequence[ClipperCard]  # bank cards not in ``rides`` in full
    recap: Recap | None = None  # with December's


@dataclass(frozen=True)
class FirstImport:
    """What a new rider's whole history came to."""

    rides: int
    first: str  # the month of the oldest ride, 'YYYY-MM'
    systems: int
    top: Top | None
    busiest: tuple[str, int] | None  # month and rides, with more than one month
    streak: int  # most days in a row, 0 if never enough to mention


def build_first_import(accounts: list[str], ql: QueryLayer) -> FirstImport | None:
    """None without rides."""
    months: Counter[str] = Counter()
    for b in ql.monthly_by_category(accounts):
        if b.count:
            months[b.period] += b.count
    if not months:
        return None
    rows = ql.route_counts(accounts)
    busiest = max(months.items(), key=lambda m: (m[1], m[0]))
    streak = best_streak([day for day, _ in ql.rides_by_day(accounts)], "days")
    return FirstImport(
        rides=months.total(),
        first=min(months),
        systems=len({r[0] for r in rows}),
        top=most_ridden(rows) if rows else None,
        busiest=busiest if len(months) > 1 else None,
        streak=streak.length if streak else 0,
    )


def previous(period: str) -> str:
    first = date.fromisoformat(f"{period}-01")
    return f"{first - timedelta(days=1):%Y-%m}"


def build_month(
    user: User,
    cards: list[ClipperCard],
    period: str,
    ql: QueryLayer,
    store: UserStore,
    today: date,
    waiting_on: Sequence[ClipperCard] = (),
) -> Month | None:
    """None when there's nothing to say: no rides, and no recap to open."""
    accounts = [c.account_number for c in cards]
    buckets = ql.monthly_by_category(accounts)
    mine = [b for b in buckets if b.period == period]
    bikes = sum(b.count for b in mine if b.category == LYFT_BIKE)
    transit = [b for b in mine if b.category != LYFT_BIKE]
    rides = sum(b.count for b in transit)
    bikes_only = not rides and bool(bikes)

    rows = ql.route_counts(accounts)
    recap = None
    if period.endswith("-12") and int(period[:4]) in open_years(rows, today):
        recap = load_recap(int(period[:4]), user, cards, ql, store, today)
    if not (rides or bikes or recap):
        return None

    counted = [b for b in buckets if (b.category == LYFT_BIKE) == bikes_only]
    months: Counter[str] = Counter()
    for b in counted:
        if b.period <= period:
            months[b.period] += b.count
    first = min((p for p, n in months.items() if n), default=period)
    before = months[previous(period)]
    comparable = first < period and before and not waiting_on

    counted_rows = [r for r in rows if (r[0] == LYFT_BIKE) == bikes_only]
    then = [r for r in counted_rows if r[5] == period]
    news = _news(user, cards, period, ql, counted_rows, months, bikes_only)
    race = None
    if rides and not waiting_on:
        people = store.get_comparison_cards(user, cards)
        race = period_places(user, people, ql, [period], lyft=False, today=today)
    return Month(
        period=period,
        rides=rides or bikes,
        bikes_only=bikes_only,
        spent=round(sum(b.total_fare for b in transit)),
        before=before if comparable else None,
        top=most_ridden(then) if then and not bikes_only else None,
        bikes=0 if bikes_only else bikes,
        news=[_line(n) for n in news if n.key != f"month:{period}"][:MAX_NEWS],
        record=any(n.key == f"month:{period}" for n in news),
        race=race.get(period) if race else None,
        waiting_on=waiting_on,
        recap=recap,
    )


def _line(news: News) -> tuple[str, str]:
    """('New line', 'Muni 28')."""
    if news.key.startswith("streak:"):
        return "Longest streak", news.detail.partition(",")[0]
    return news.label, news.title


def _news(
    user: User,
    cards: Sequence[ClipperCard],
    period: str,
    ql: QueryLayer,
    rows: Sequence[tuple],
    months: Mapping[str, int],
    bikes_only: bool,
) -> list[News]:
    """What was new that month: the dashboard's news, as of its last day."""
    if not user.news_from or bikes_only:
        return []
    start = date.fromisoformat(f"{period}-01")
    last = (start + timedelta(days=32)).replace(day=1) - timedelta(days=1)
    transit = [c.account_number for c in cards if c.kind != "lyft"]
    days = [(day, n) for day, n in ql.rides_by_day(transit) if day <= last]
    rows = [r for r in rows if r[7][:10] <= last.isoformat()]
    routes = summarize(rows)
    if not routes:
        return []
    found = latest_news(
        rows,
        days=days,
        months=months,
        reach=routes.collections,
        systems=(routes.systems, routes.systems_total),
        since=local_date(user.news_from),
        through=last,
        current=last.day,
    )
    return [n for n in found if n.key.startswith(NEWS_KINDS) and start <= n.day <= last]
