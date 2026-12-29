"""Tests for Clipper CSV parsing."""

from datetime import date, datetime, timedelta

import pytest

from clippertv.ingest import clipper
from clippertv.ingest.clipper import parse_csv

SAMPLE_CSV = """"ACCOUNT NUMBER","END DATE/TIME","END LOCATION","FARE","OPERATOR","PASS","START DATE/TIME","START LOCATION","TRIP ID"
"100000000002","N/A","N/A","$2.85","Muni","Cash Value ","02/28/2026 23:45:19","Haight/Noriega","11052564"
"100000000002","02/28/2026 22:00:43","16th Street / Mission","$5.35","BART","Cash Value ","02/28/2026 21:16:16","Fruitvale","11047705"
"100000000002","N/A","N/A","$0.00","Muni","N/A","02/22/2026 18:41:36","NONE","10003757"
"""


class TestParseCSV:
    """CSV rows come back as Clipper sent them, with blanks as None."""

    def test_row_count(self):
        assert len(parse_csv(SAMPLE_CSV)) == 3

    def test_fare_parsed_as_float(self):
        rides = parse_csv(SAMPLE_CSV)
        assert rides[0].fare == 2.85
        assert rides[1].fare == 5.35

    def test_zero_fare(self):
        assert parse_csv(SAMPLE_CSV)[2].fare == 0.0

    def test_na_end_datetime_is_none(self):
        assert parse_csv(SAMPLE_CSV)[0].end_datetime is None

    def test_valid_end_datetime_parsed(self):
        assert parse_csv(SAMPLE_CSV)[1].end_datetime == datetime(2026, 2, 28, 22, 0, 43)

    def test_na_end_location_is_none(self):
        assert parse_csv(SAMPLE_CSV)[0].end_location is None

    def test_valid_end_location(self):
        assert parse_csv(SAMPLE_CSV)[1].end_location == "16th Street / Mission"

    def test_none_start_location_is_null(self):
        assert parse_csv(SAMPLE_CSV)[2].start_location is None

    def test_pass_type_stripped(self):
        assert parse_csv(SAMPLE_CSV)[0].pass_type == "Cash Value"

    def test_na_pass_type(self):
        assert parse_csv(SAMPLE_CSV)[2].pass_type is None

    def test_trip_id_is_string(self):
        assert parse_csv(SAMPLE_CSV)[0].trip_id == "11052564"

    def test_start_datetime_is_datetime(self):
        assert parse_csv(SAMPLE_CSV)[0].start_datetime == datetime(
            2026, 2, 28, 23, 45, 19
        )

    def test_account_number_preserved(self):
        assert parse_csv(SAMPLE_CSV)[0].account_number == "100000000002"

    def test_empty_csv_returns_nothing(self):
        assert parse_csv("") == []

    def test_row_without_trip_id_is_skipped(self):
        csv_text = SAMPLE_CSV.replace('"11052564"', '""')
        assert [r.trip_id for r in parse_csv(csv_text)] == ["11047705", "10003757"]

    def test_byte_order_mark_is_ignored(self):
        rides = parse_csv("\ufeff" + SAMPLE_CSV)
        assert rides[0].account_number == "100000000002"

    @pytest.mark.parametrize(
        "text",
        [
            "<html><title>Log In</title></html>",
            SAMPLE_CSV.replace("TRIP ID", "RIDE ID"),
            SAMPLE_CSV.replace("02/28/2026 23:45:19", "2026-02-28 23:45"),
        ],
    )
    def test_a_changed_format_is_an_error_not_an_empty_history(self, text):
        with pytest.raises(ValueError, match="ride history has"):
            parse_csv(text)


HEADER = SAMPLE_CSV.splitlines()[0]


def capped_clipper(monkeypatch, rides_per_day):
    """Stand in for Clipper: only the newest 100 rows of what's asked for."""
    asked = []

    def download(_session, start, end, **_):
        asked.append((start, end))
        first, last = date.fromisoformat(start), date.fromisoformat(end)
        rows = [
            f'"1","N/A","N/A","$1.00","Muni","N/A","{day:%m/%d/%Y} 08:00:00","X",'
            f'"{day}-{n}"'
            for back in range((last - first).days + 1)
            for day in [last - timedelta(days=back)]
            for n in range(rides_per_day)
        ]
        return "\n".join([HEADER, *rows[:100]]) if rows else ""

    monkeypatch.setattr(clipper, "download_csv", download)
    return asked


@pytest.mark.parametrize("newest_first", [True, False])
def test_a_full_download_is_split_until_no_ride_is_cut_off(monkeypatch, newest_first):
    asked = capped_clipper(monkeypatch, rides_per_day=8)
    chunks = clipper.iter_transactions(
        clipper.ClipperSession(), "2026-01-01", "2026-03-15", newest_first=newest_first
    )
    days = [[r.start_datetime for r in parse_csv(text)] for text in chunks]
    rides = [when for chunk in days for when in chunk if when]
    assert len(rides) == 74 * 8
    assert len({(when.date()) for when in rides}) == 74
    order = [chunk[0] for chunk in days]
    assert order == sorted(order, reverse=newest_first)
    assert len(asked) > len(days)


def test_a_full_single_day_is_reported_and_kept(monkeypatch):
    capped_clipper(monkeypatch, rides_per_day=120)
    errors = []
    monkeypatch.setattr(clipper.logs, "error", lambda name, **_: errors.append(name))
    texts = list(
        clipper.iter_transactions(clipper.ClipperSession(), "2026-01-01", "2026-01-01")
    )
    assert (len(texts), errors) == (1, ["clipper.day_full"])


@pytest.mark.parametrize("days", [30, 91])
def test_every_day_is_asked_for_once_whatever_the_length(days):
    first = date(2026, 1, 1)
    for length in range(200):
        last = first + timedelta(days=length)
        covered = []
        for start, end in clipper._chunks(first.isoformat(), last.isoformat(), days):
            day = date.fromisoformat(start)
            while day <= date.fromisoformat(end):
                covered.append(day)
                day += timedelta(days=1)
        assert covered == [first + timedelta(days=n) for n in range(length + 1)]


def test_long_chunks_still_ask_for_the_newest_month_alone():
    chunks = clipper._chunks("2023-01-01", "2026-12-29", 91)
    assert chunks[-1] == ("2026-11-29", "2026-12-29")
    assert len(chunks) == 17
