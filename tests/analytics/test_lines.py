from clippertv.analytics.lines import COLLECTABLE, summarize, top_line


def test_summarize_lines():
    rows = [
        ("7", "2025-01", 10, "2025-02-01T08:00:00"),
        ("7", "2026-01", 5, "2026-01-01T08:00:00"),
        ("49", "2026-01", 3, "2026-03-01T08:00:00"),
        ("15", "2024-01", 1, "2024-01-27T09:00:00"),
        ("38R", "2026-01", 1, "2026-06-01T09:00:00"),
        ("MTANONE", "2024-01", 40, "2024-01-01T09:00:00"),  # not a line
        (None, "2026-01", 6, "2026-01-02T09:00:00"),
    ]
    s = summarize(rows)
    assert s is not None
    assert [(x.code, x.total) for x in s.lines] == [
        ("7", 15),
        ("49", 3),
        ("15", 1),
        ("38R", 1),
    ]
    assert s.lines[0].by_year == {"2025": 10, "2026": 5}
    assert s.years == ["2024", "2025", "2026"]
    assert (s.known, s.muni_total) == (20, 66)
    assert s.ridden == 4 and s.collectable == len(COLLECTABLE)
    assert ("7", "Haight/Noriega") not in s.missing
    assert s.newest.code == "38R"
    assert s.rarest.code == "38R"  # once, like the 15, but more recently


def test_bus_substitutes_and_the_e_are_not_collected():
    assert "NBUS" not in COLLECTABLE and "E" not in COLLECTABLE
    assert "N" in COLLECTABLE and "PH" in COLLECTABLE


def test_no_known_line():
    assert summarize([(None, "2026-01", 3, "2026-01-01T08:00:00")]) is None


def test_top_line():
    rows = [
        ("7", "2026-11", 5, "2026-11-01T08:00:00"),
        ("49", "2026-11", 6, "2026-11-02T08:00:00"),
        ("49", "2026-10", 1, "2026-10-02T08:00:00"),
        (None, "2026-11", 9, "2026-11-03T08:00:00"),
    ]
    assert top_line(rows, "2026-11") == ("49", "Van Ness/Mission", 6)
    assert top_line(rows, "2026-09") is None
