"""What's on offer to share, and the numbers that go on each image."""

import re
from datetime import date, timedelta

from clippertv.share.build import ShareData


def _row(op, month, rides, *, mode=None, route=None, a=None, b=None):
    return (op, mode or op, route, a, b, month, rides, f"{month}-02T08:00:00")


def _data(rows, days=(), *, today=date(2026, 12, 23), before=0, **kwargs):
    asked = []

    def rides_between(start, end):
        asked.append((start, end))
        return before

    data = ShareData(
        rows, days, name="Sam", today=today, rides_between=rides_between, **kwargs
    )
    return data, asked


def _text(svg):
    return re.findall(r">([^<>]+)</text>", svg)


TWO_YEARS = [_row("AC Transit", "2025-01", 40, route="6"), _row("BART", "2026-11", 60)]


def test_year_under_way_compares_the_same_days():
    data, asked = _data(TWO_YEARS, before=40)
    text = _text(data.svg("rides:2026"))
    assert asked == [(date(2025, 1, 1), date(2025, 12, 24))]
    assert "20 more than" in text and "this time in 2025" in text
    assert "60" in text and "SAM’S 2026" in text


def test_finished_month_compares_all_of_the_one_before():
    data, asked = _data(TWO_YEARS, before=50)
    text = _text(data.svg("rides:2026-11"))
    assert asked == [(date(2026, 10, 1), date(2026, 11, 1))]
    assert "10 more" in text and "than in October" in text


def test_month_under_way_compares_the_same_days():
    data, asked = _data([*TWO_YEARS, _row("BART", "2026-12", 9)], before=2)
    data.svg("rides:2026-12")
    assert asked == [(date(2026, 11, 1), date(2026, 11, 24))]


def test_fewer_rides_goes_unmentioned():
    data, _ = _data(TWO_YEARS, before=90)
    assert not any("fewer" in t or "more" in t for t in _text(data.svg("rides:2026")))


def test_no_comparison_with_a_period_before_the_history_starts():
    data, asked = _data([_row("BART", "2025-06", 5), _row("BART", "2026-02", 60)])
    data.svg("rides:2026")
    data.svg("rides:2025-06")
    assert asked == []


def test_unfinished_period_with_a_stale_bank_card_is_not_compared():
    data, asked = _data(TWO_YEARS, whole=False)
    assert "so far" in _text(data.svg("rides:2026"))
    assert asked == []


def test_systems_counts_the_ferries_once():
    rows = [_row("SF Bay Ferry", "2026-01", 1), _row("Golden Gate Ferry", "2026-01", 1)]
    data, _ = _data(rows)
    text = _text(data.svg("systems"))
    assert text[text.index("SAM’S BAY AREA") + 1] == "1" and "SYSTEM" in text


def test_lines_on_offer_never_name_a_station_pair():
    rows = [
        _row("AC Transit", "2026-01", 5, route="6"),
        _row("BART", "2026-01", 9, a="bart:CIVC", b="bart:12TH"),
    ]
    data, _ = _data(rows)
    keys = [c.key for g in data.groups() if g.kind == "line" for c in g.choices]
    assert keys == ["line:2026:BART", "line:2026:AC Transit:6"]
    text = " ".join(_text(data.svg("line:2026:BART")))
    assert "stations" in text and "Civic" not in text
    assert "6" in _text(data.svg("line:2026:AC Transit:6"))


def test_line_list_is_short_with_lyft_bike_last():
    rows = [_row("AC Transit", "2026-01", 20 - n, route=str(n)) for n in range(1, 9)]
    rows += [_row("Lyft Bike", f"{y}-01", 99) for y in (2025, 2026)]
    rows.append(_row("BART", "2025-01", 1))
    data, _ = _data(rows)

    def keys(asked=None):
        groups = data.groups(asked)
        return [c.key for g in groups if g.kind == "line" for c in g.choices]

    top = [f"line:2026:AC Transit:{n}" for n in range(1, 6)]
    rest = ["line:2025:BART", "line:2026:Lyft Bike", "line:2025:Lyft Bike"]
    assert keys() == top + rest
    # The dashboard's icon for a line further down still opens at it.
    assert keys("line:2026:AC Transit:8") == [*top, "line:2026:AC Transit:8", *rest]
    assert keys("line:2026:AC Transit:2") == keys("nope") == top + rest


def test_short_runs_are_not_offered_as_streaks():
    data, _ = _data(TWO_YEARS, [date(2026, 11, 2), date(2026, 11, 3)])
    assert "streak" not in [g.kind for g in data.groups()]
    assert data.svg("streak:days") is None


def test_every_offered_choice_draws():
    days = [date(2026, 12, 1) + timedelta(i) for i in range(22)]
    data, _ = _data(TWO_YEARS, days)
    keys = [c.key for g in data.groups() for c in g.choices]
    assert "months" in keys
    assert "streak:days" in keys and "streak:weeks" in keys
    assert all(data.svg(key) for key in keys)


def test_unknown_keys_draw_nothing():
    data, _ = _data(TWO_YEARS)
    for key in ("", "rides:1999", "rides:", "line:2026:BART:X", "line:2026", "nope"):
        assert data.svg(key) is None


def test_all_time_counts_everything_and_says_since_when():
    data, asked = _data(TWO_YEARS)
    text = _text(data.svg("rides:all"))
    assert "100" in text and "since January 2025" in text
    assert asked == []


def test_only_a_streak_still_going_is_offered():
    days = [date(2026, 10, 1) + timedelta(i) for i in range(30)]
    data, _ = _data(TWO_YEARS, days)
    assert "streak" not in [g.kind for g in data.groups()]
    assert data.svg("streak:days") is None and data.svg("streak:weeks") is None


def test_skyline_shows_the_last_12_months_quiet_ones_included():
    rows = [_row("BART", "2025-06", 7), _row("BART", "2025-12", 5)]
    data, _ = _data([*rows, _row("Muni", "2026-11", 61)])
    text = _text(data.svg("months"))
    assert "SAM’S LAST 12 MONTHS" in text and "66" in text
    assert text.count("0") == 10 and "7" not in text


def test_a_short_history_has_no_skyline():
    data, _ = _data([_row("BART", "2026-11", 7), _row("BART", "2026-12", 5)])
    assert data.svg("months") is None
    assert "months" not in [c.key for g in data.groups() for c in g.choices]


def test_totals_leave_out_lyft_bike_beside_transit():
    bike = _row("Lyft Bike", "2026-11", 30)
    data, _ = _data([_row("BART", "2026-11", 12), bike])
    text = _text(data.svg("rides:2026-11"))
    assert "12" in text and "42" not in text and "Lyft Bike" not in text
    # It keeps an image of its own.
    assert "30" in _text(data.svg("line:2026:Lyft Bike"))

    alone, _ = _data([bike])
    assert "30" in _text(alone.svg("rides:2026-11"))


def test_skyline_leaves_out_lyft_bike():
    rides = [_row("BART", f"2026-{m}", 5) for m in ("10", "11", "12")]
    data, _ = _data([*rides, _row("Lyft Bike", "2026-11", 30)])
    text = _text(data.svg("months"))
    assert "15" in text and "35" not in text
