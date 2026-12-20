from clippertv.analytics.routes import summarize, system_lines, top_route


def row(op, route, a, b, month, rides, first, mode=None):
    return (op, mode or op, route, a, b, month, rides, first)


ROWS = [
    row("Muni", "7", None, None, "2025-01", 10, "2025-01-02T08:00:00", "Muni Bus"),
    row("Muni", "7", None, None, "2026-01", 5, "2026-01-01T08:00:00", "Muni Bus"),
    row("Muni", "MTANONE", None, None, "2024-01", 40, "2024-01-01T09:00:00"),
    row("BART", None, "bart:CIVC", "bart:12TH", "2026-01", 6, "2026-01-03T08:00:00"),
    row("BART", None, "bart:12TH", "bart:CIVC", "2026-01", 4, "2026-01-04T08:00:00"),
    row("BART", None, "bart:CIVC", None, "2026-01", 1, "2026-01-05T08:00:00"),
    row("AC Transit", "6", None, None, "2024-03", 1, "2024-03-01T09:00:00"),
    row("AC Transit", "9999", None, None, "2024-03", 2, "2024-03-02T09:00:00"),
]


def test_routes_across_systems():
    s = summarize(ROWS)
    assert s is not None
    assert [(r.system, r.code, r.total) for r in s.routes] == [
        ("Muni", "7", 15),
        ("BART", None, 10),  # both directions together
        ("AC Transit", "6", 1),
    ]
    muni, bart = s.routes[0], s.routes[1]
    assert muni.label == "Muni 7 Haight/Noriega"
    assert muni.rides == {"line": "Muni:7"}
    assert bart.name == "12th Street ↔ Civic Center"
    assert bart.rides == {"trip": "bart:12TH|bart:CIVC"}
    assert (s.known, s.rides_total) == (26, 69)
    assert s.newest.system == "BART"
    assert (s.latest_year, s.new_this_year) == ("2026", 1)  # the BART pair
    cols = {c.system: c for c in s.collections}
    muni_total = len(system_lines("Muni")[1])
    assert (cols["Muni"].seen, cols["Muni"].total) == (1, muni_total)
    assert (cols["BART"].seen, cols["BART"].total) == (2, 50)
    ac_total = len(system_lines("AC Transit")[1])
    assert (cols["AC Transit"].seen, cols["AC Transit"].total) == (1, ac_total)
    assert "Caltrain" not in cols  # never ridden


def test_top_route():
    assert top_route(ROWS, "2026-01").system == "BART"
    assert top_route(ROWS, "2023-01") is None


def test_systems_top_station_and_bart_lines():
    s = summarize(ROWS)
    assert (s.systems, s.systems_total) == (3, 23)
    assert s.top_station == ("BART", "Civic Center", 11)
    bart = s.routes[1]
    # Red and Yellow run 12th Street to Civic Center; Orange stays in the East Bay
    assert {line for line, _ in bart.lines} == {"Red", "Yellow"}
