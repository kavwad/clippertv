"""Places among friends, by month and year."""

from datetime import date

from clippertv.analytics.standings import (
    Racer,
    all_time,
    headline_period,
    passes,
    standing,
)

TODAY = date(2026, 12, 25)


def _racer(name, rides, *, fetched=TODAY, span=("2026-01", "2026-11"), me=False):
    return Racer(name, "#000000", rides, span, fetched, me)


def _places(result):
    return [(row.name, row.place) for row in result.rows]


def test_month_under_way():
    racers = [
        _racer("Sam", {"2026-12": 41}, me=True),
        _racer("Maya", {"2026-12": 45}),
        _racer("Theo", {"2026-12": 52}),
    ]
    result = standing(racers, "2026-12", TODAY)
    assert _places(result) == [("Theo", "1st"), ("Maya", "2nd"), ("Sam", "3rd")]
    assert (result.place, result.gap, result.live) == ("3rd", "4 behind Maya", True)
    assert not result.first
    assert result.rows[0].share == 1


def test_ahead_and_tied():
    me = _racer("Sam", {"2026-12": 41}, me=True)
    maya = _racer("Maya", {"2026-12": 35})
    assert standing([me, maya], "2026-12", TODAY).gap == "6 ahead of Maya"

    theo = _racer("Theo", {"2026-12": 41})
    ana = _racer("Ana", {"2026-12": 35})
    result = standing([theo, me, maya, ana], "2026-12", TODAY)
    assert result.gap == "tied with Theo"
    # Tied people share a place, and the next one is skipped.
    assert _places(result) == [
        ("Sam", "1st"),
        ("Theo", "1st"),
        ("Maya", "3rd"),
        ("Ana", "3rd"),
    ]


def test_people_behind_sit_out_what_is_under_way():
    racers = [
        _racer("Sam", {"2026-10": 5, "2026-12": 4}, me=True),
        _racer("Maya", {"2026-10": 9, "2026-12": 3}, fetched=date(2026, 12, 22)),
        _racer("Theo", {"2026-10": 7}, fetched=date(2026, 11, 2)),
    ]
    month = standing(racers, "2026-12", TODAY)
    assert _places(month) == [("Sam", "1st"), ("Maya", "2nd")]
    assert month.sitting_out == ["Theo"]
    assert standing(racers, "2026", TODAY).sitting_out == ["Theo"]
    # A finished month has everyone whose data covers it.
    october = standing(racers, "2026-10", TODAY)
    assert (october.place, october.sitting_out) == ("3rd", [])


def test_finished_periods_need_data_that_covers_them():
    racers = [
        _racer("Sam", {"2025-06": 3}, span=("2025-06", "2026-11"), me=True),
        _racer("Maya", {"2025-01": 9}, span=("2025-01", "2025-06")),
    ]
    assert standing(racers, "2025-06", TODAY).place == "1st"
    assert standing(racers, "2025-07", TODAY) is None  # nothing known for Maya
    assert standing(racers, "2025-05", TODAY) is None  # nor for the viewer
    assert standing(racers, "2025", TODAY) is None


def test_no_race_without_the_viewer_or_company():
    maya = _racer("Maya", {"2026-12": 3})
    assert standing([maya, _racer("Theo", {"2026-12": 3})], "2026-12", TODAY) is None
    me = _racer("Sam", {"2026-12": 3}, me=True)
    assert standing([me], "2026-12", TODAY) is None
    stale = _racer("Sam", {"2026-12": 3}, fetched=date(2026, 12, 10), me=True)
    assert standing([stale, maya], "2026-12", TODAY) is None


def test_first_days_of_a_month_give_last_months_result():
    def period(day, month="2027-01"):
        me = _racer("Sam", {}, fetched=day, me=True)
        return headline_period([me], month, day)

    assert period(date(2027, 1, 3)) == "2026-12"
    assert period(date(2027, 1, 4)) == "2027-01"
    # No rides yet this month: the page is about last month already.
    assert period(date(2027, 1, 3), month="2026-12") == "2026-12"


def test_places_past_the_teens():
    ahead = [_racer(f"R{i}", {"2026-12": 100 + i}) for i in range(10)]
    me = _racer("Sam", {"2026-12": 1}, me=True)
    assert standing([me, *ahead], "2026-12", TODAY).place == "11th"
    more = [_racer(f"S{i}", {"2026-12": 200 + i}) for i in range(11)]
    assert standing([me, *ahead, *more], "2026-12", TODAY).place == "22nd"


def _december(*rides: tuple[int, int]) -> dict[date, int]:
    """Rides by day of December, from (day, rides)."""
    return {date(2026, 12, day): n for day, n in rides}


def _pass(mine, theirs, *, today=TODAY, since=None, fetched=None):
    sam, maya = (
        Racer(
            name,
            "#000000",
            {"2026-12": sum(days.values())},
            None,
            fetched or today,
            me=name == "Sam",
            id=name,
            days=days,
            since=since if name == "Maya" else None,
        )
        for name, days in (("Sam", mine), ("Maya", theirs))
    )
    found = passes([sam, maya], today)
    assert len(found) <= 1
    return (found[0].ahead, found[0].day.day, found[0].lead) if found else None


def test_passing_and_being_passed():
    mine, theirs = _december((2, 1), (12, 6)), _december((3, 4))
    assert _pass(mine, theirs) == (True, 12, 3)
    assert _pass(theirs, mine) == (False, 12, 3)
    # Always ahead: nobody was passed.
    assert _pass(_december((2, 9)), theirs) is None


def test_a_months_first_week_is_quiet():
    mine, theirs = _december((2, 1), (6, 6)), _december((3, 4))
    assert _pass(mine, theirs) is None
    # The lead taken that week is the one to lose.
    assert _pass(mine, _december((3, 4), (9, 9))) == (False, 9, 6)


def test_a_pass_needs_a_clear_lead():
    theirs = _december((3, 4))
    assert _pass(_december((2, 1), (12, 4)), theirs) is None
    assert _pass(_december((2, 1), (12, 4), (15, 1)), theirs) == (True, 15, 2)


def test_a_pass_goes_once_it_no_longer_holds():
    mine = _december((2, 1), (12, 5))
    assert _pass(mine, _december((3, 4))) == (True, 12, 2)
    assert _pass(mine, _december((3, 4), (20, 2))) is None  # tied
    assert _pass(mine, _december((3, 4), (20, 3))) is None  # behind, by one
    assert _pass(mine, _december((3, 4), (20, 4))) == (False, 20, 2)


def test_passes_from_before_they_linked_are_not_news():
    mine, theirs = _december((2, 1), (12, 6)), _december((3, 4))
    assert _pass(mine, theirs, since=date(2026, 12, 12)) is None
    assert _pass(mine, theirs, since=date(2026, 12, 11))


def test_a_pass_waits_for_both_peoples_full_day():
    mine, theirs = _december((2, 1), (25, 6)), _december((3, 4))
    assert _pass(mine, theirs) is None
    assert _pass(mine, theirs, today=date(2026, 12, 26)) == (True, 25, 3)


def _all_time(*racers):
    months = ("2026-09", "2026-10", "2026-11", "2026-12")
    return all_time(s for m in months if (s := standing(racers, m, TODAY)))


def test_all_time_counts_finished_months_in_first():
    me = _racer(
        "Sam", {"2026-09": 5, "2026-10": 9, "2026-11": 9, "2026-12": 99}, me=True
    )
    maya = _racer("Maya", {"2026-09": 8, "2026-10": 9, "2026-11": 4})
    # Theo's data starts in November: he isn't behind for the months before.
    theo = _racer("Theo", {"2026-11": 7}, span=("2026-11", "2026-11"))
    result = _all_time(me, maya, theo)
    assert result.months == 2  # October was a tie; December isn't over
    # Theo never led, so he isn't listed.
    assert [(r.name, r.months) for r in result.leaders] == [("Sam", 2), ("Maya", 2)]


def test_all_time_best_finish_is_the_latest():
    me = _racer("Sam", {"2026-09": 5, "2026-10": 6, "2026-11": 1}, me=True)
    maya = _racer("Maya", {"2026-09": 8, "2026-10": 9, "2026-11": 4})
    theo = _racer("Theo", {"2026-09": 1, "2026-10": 1, "2026-11": 2})
    result = _all_time(me, maya, theo)
    assert result.months == 0
    assert [(r.name, r.months) for r in result.leaders] == [("Maya", 3), ("Sam", 0)]
    assert (result.best.place, result.best.period) == ("2nd", "2026-10")
    assert _all_time(me) is None
