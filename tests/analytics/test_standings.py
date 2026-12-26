"""Places among friends, by month and year."""

from datetime import date

from clippertv.analytics.standings import Racer, headline_period, standing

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
