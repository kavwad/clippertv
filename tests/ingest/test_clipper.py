"""Tests for Clipper CSV parsing."""

from datetime import datetime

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
