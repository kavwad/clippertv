"""What counts as news for a rider, and what doesn't."""

from datetime import date, datetime, timedelta

from clippertv.analytics.news import firsts, latest_news, ride_tags
from clippertv.analytics.standings import Pass, Racer

THROUGH = date(2026, 12, 24)
JOINED = date(2026, 1, 1)


def _row(op, ts, route=None, start=None, end=None):
    return (op, op, route, start, end, ts[:7], 1, ts)


OLD = _row("Muni", "2026-01-05T08:00:00", "7")


def _news(rows=(OLD,), days=(), months=None, **kwargs):
    args = {
        "reach": [],
        "systems": (2, 23),
        "since": JOINED,
        "through": THROUGH,
        **kwargs,
    }
    return latest_news(rows, days=days, months=months or {}, **args)


def _daily(first: date, *counts: int) -> list[tuple[date, int]]:
    return [(first + timedelta(days=i), n) for i, n in enumerate(counts) if n]


def test_a_first_ride_is_tagged_with_its_biggest_first():
    when = "2026-12-20T09:00:00"
    rows = [
        OLD,
        _row("SamTrans", when, "ECR"),
        _row("Muni", "2026-12-21T09:00:00", "28"),
        _row("BART", "2026-12-22T09:00:00", None, "bart:16TH", "bart:MLBR"),
        _row("BART", "2026-12-23T09:00:00", None, "bart:16TH", "bart:EMBR"),
    ]
    assert ride_tags(rows) == {
        ("SamTrans", datetime.fromisoformat(when)): "New system",
        ("Muni", datetime(2026, 12, 21, 9)): "New line",
        ("BART", datetime(2026, 12, 22, 9)): "New system",
        ("BART", datetime(2026, 12, 23, 9)): "New station",
    }
    news = _news(rows)
    assert [(n.label, n.title) for n in news] == [
        ("New system", "SamTrans"),
        ("New system", "BART"),
        ("New station", "Embarcadero"),
        ("New line", "Muni 28"),
    ]
    assert news[0].detail == "2 of 23 systems"


def test_someone_new_to_transit_has_no_firsts():
    rows = [
        _row("Muni", "2026-12-01T08:00:00", "7"),
        _row("Muni", "2026-12-02T08:00:00", "28"),
        _row("SamTrans", "2026-12-03T08:00:00", "ECR"),
    ]
    assert firsts(rows) == []
    assert _news(rows) == []


def test_imported_history_is_not_news():
    rows = [OLD, _row("SamTrans", "2026-12-20T09:00:00", "ECR")]
    assert _news(rows)
    assert _news(rows, since=date(2026, 12, 20)) == []
    assert _news(rows, since=None) == []


def test_dismissed_and_old_news_is_gone():
    rows = [OLD, _row("SamTrans", "2026-12-20T09:00:00", "ECR")]
    [news] = _news(rows)
    assert _news(rows, seen=[news.key]) == []
    assert _news(rows, through=date(2027, 2, 1)) == []


def test_bike_docks_and_unlisted_lines_are_not_firsts():
    rows = [
        OLD,
        _row("Lyft Bike", "2026-12-20T09:00:00", None, "baywheels:1", "baywheels:2"),
        _row("Muni", "2026-12-20T09:00:00", "ZZZ"),
    ]
    assert firsts(rows) == []


MONTHS = {f"2026-{m:02}": 20 + m for m in range(5, 12)}  # November's 31 is most


def test_busiest_month_counts_from_the_day_it_passed_the_record():
    days = _daily(date(2026, 12, 1), *[2] * 20)
    [news] = _news(days=days, months={**MONTHS, "2026-12": 40})
    assert news.title == "Busiest month yet"
    assert news.detail == "40 rides in December, up from 31 in November"
    assert news.day == date(2026, 12, 16)
    assert news.share == "rides:2026-12"
    # Already the busiest when the first import finished.
    since = date(2026, 12, 18)
    assert _news(days=days, months={**MONTHS, "2026-12": 40}, since=since) == []


def test_a_busiest_month_needs_months_to_beat():
    days = _daily(date(2026, 12, 1), *[2] * 20)
    months = {"2026-10": 5, "2026-11": 6, "2026-12": 40}
    assert _news(days=days, months=months) == []


def test_busiest_month_since_waits_for_the_month_to_end():
    months = {"2025-11": 50, "2026-03": 40, "2026-04": 12, "2026-06": 9}
    months |= {"2026-08": 10, "2026-10": 25}
    assert _news(months=months, through=date(2026, 10, 30)) == []
    [news] = _news(months=months, through=date(2026, 11, 2))
    assert (news.title, news.detail) == (
        "Busiest month since March",
        "25 rides in October",
    )


def test_round_numbers():
    days = _daily(date(2026, 12, 1), *[1] * 24)
    [news] = _news(days=days, months={"2026-01": 990, "2026-12": 24})
    assert (news.title, news.detail) == ("1,000 rides", "Since January 2026")
    assert news.day == date(2026, 12, 10)
    assert _news(days=days, months={"2026-01": 60, "2026-12": 24}) == []


def test_longest_streak():
    days = _daily(date(2026, 6, 1), *[1] * 8) + _daily(date(2026, 12, 14), *[1] * 11)
    [news] = _news(days=days)
    assert (news.title, news.detail) == ("Longest streak yet", "11 days, up from 8")
    assert news.day == date(2026, 12, 22)
    assert news.brief == "longest streak"
    # A tie isn't a record.
    tied = _daily(date(2026, 6, 1), *[1] * 11) + _daily(date(2026, 12, 14), *[1] * 11)
    assert _news(days=tied) == []


def test_busiest_week_and_day():
    # Six rides on one day, in a week of eleven; never more than four before.
    days = [
        *_daily(date(2026, 8, 3), 4, 0, 4),
        *_daily(date(2026, 12, 21), 3, 6, 0, 2),
    ]
    # A record day in a record week isn't news twice.
    [week] = _news(days=days)
    assert (week.title, week.detail) == ("Busiest week yet", "11 rides, up from 8")
    assert _news(days=days, seen=[week.key]) == []

    days[1] = (date(2026, 8, 5), 9)  # a busier week, and day, before
    assert _news(days=days) == []
    days[1] = (date(2026, 8, 5), 4)
    days = [*_daily(date(2026, 8, 3), 4, 4, 4), *_daily(date(2026, 12, 22), 6)]
    [day] = _news(days=days)
    assert (day.title, day.detail) == (
        "Busiest day yet",
        "6 rides on Dec 22, up from 4",
    )


def _passed(*, ahead=True, day=20, before=None, lead=3):
    maya = Racer("Maya", "#123456", {}, None, None, id="m")
    when = date(2026, 12, day)
    return Pass("2026-12", maya, ahead, lead, "2nd", when, before)


def test_passing_a_friend():
    [news] = _news(passes=[_passed()])
    assert (news.title, news.detail) == (
        "You passed Maya",
        "You’re in second place for December",
    )
    assert news.brief == "you passed Maya"
    [news] = _news(passes=[_passed(ahead=False, lead=1)])
    assert (news.title, news.detail) == ("Maya passed you", "1 ride to catch up")
    assert news.brief == "Maya passed you"


def test_a_dismissed_pass_stays_gone_when_late_rides_move_its_day():
    [news] = _news(passes=[_passed(day=20)])
    assert _news(passes=[_passed(day=19)], seen=[news.key]) == []
    # Being passed, or passing Maya again after that, is news.
    assert _news(passes=[_passed(ahead=False, day=22)], seen=[news.key])
    again = _passed(day=23, before=date(2026, 12, 22))
    assert _news(passes=[again], seen=[news.key])
