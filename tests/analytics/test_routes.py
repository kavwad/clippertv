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
    assert (s.latest_year, len(s.new_routes)) == ("2026", 1)  # the BART pair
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
    assert {b.line for b in bart.lines} == {"Red", "Yellow"}


def test_bike_rides_are_dock_pairs():
    a = "baywheels:003d58af-e449-4800-aa6d-eb1bba8ad68d"  # SFSU Park West
    b = "baywheels:03eb8b17-d20f-400c-a98a-dcbc947228af"  # Victoria Manalo Draves
    bike = [
        row("Lyft Bike", None, a, b, "2026-02", 3, "2026-02-02T08:00:00"),
        row("Lyft Bike", None, b, a, "2026-02", 2, "2026-02-03T08:00:00"),
        row("Lyft Bike", None, a, a, "2026-02", 1, "2026-02-04T08:00:00"),  # loop
    ]
    s = summarize(ROWS + bike)
    assert s is not None
    (pair,) = [r for r in s.routes if r.system == "Lyft Bike"]
    assert pair.total == 5
    assert pair.name == "SFSU Park West ↔ Victoria Manalo Draves Park"
    assert pair.rides == {"trip": f"{a}|{b}"}
    assert pair.lines == []
    docks = {c.system: c for c in s.collections}["Lyft Bike"]
    assert (docks.unit, docks.seen, docks.label) == ("docks", 2, "Lyft Bike docks")
    assert docks.total is not None and docks.total > 100
    # The top station stays a train or ferry one; bike-share isn't Clipper.
    assert s.top_station is not None and s.top_station[0] == "BART"
    assert s.systems == summarize(ROWS).systems
    # Bike pairs are too changeable for "newest" and "new in", unless they're
    # all there is.
    assert s.newest.system == "BART"
    assert [r.system for r in s.new_routes] == ["BART"]
    only_bike = summarize(bike)
    assert only_bike is not None and only_bike.newest.system == "Lyft Bike"
    assert len(only_bike.new_routes) == 1


def test_lyft_bike_excluded_from_top_route_and_most_used():
    from clippertv.analytics.summary import compute_summary
    from clippertv.data.domain import AggregateBucket

    a = "baywheels:003d58af-e449-4800-aa6d-eb1bba8ad68d"
    b = "baywheels:03eb8b17-d20f-400c-a98a-dcbc947228af"
    mixed = [
        row("Lyft Bike", None, a, b, "2026-02", 20, "2026-02-02T08:00:00"),
        row("Muni", "7", None, None, "2026-02", 3, "2026-02-03T08:00:00", "Muni Bus"),
    ]
    top = top_route(mixed, "2026-02")
    assert top is not None and top.system == "Muni"
    only_bike = [mixed[0]]
    top_bike = top_route(only_bike, "2026-02")
    assert top_bike is not None and top_bike.system == "Lyft Bike"

    summary = compute_summary(
        [
            AggregateBucket(
                period="2026-02", category="Lyft Bike", count=20, total_fare=40.0
            ),
            AggregateBucket(
                period="2026-02", category="BART", count=5, total_fare=20.0
            ),
        ],
        [],
        most_recent_date="2026-02-10",
    )
    assert summary.most_used_mode == "BART"
    bike_only = compute_summary(
        [
            AggregateBucket(
                period="2026-02", category="Lyft Bike", count=20, total_fare=40.0
            )
        ],
        [],
        most_recent_date="2026-02-10",
    )
    assert bike_only.most_used_mode == "Lyft Bike"
    # system_totals sums all rides per operator across rows
    s = summarize(mixed)
    assert s is not None and s.system_totals == [("Lyft Bike", 20), ("Muni", 3)]


def test_collections_sorted_by_percent_desc():
    s = summarize(ROWS)
    assert s is not None
    # BART: 2/50 = 4.0%, AC Transit: 1/116 (~0.86%), Muni: 1/total (~1%)
    ratios = [c.seen / c.total for c in s.collections if c.total]
    assert ratios == sorted(ratios, reverse=True)
    # Unknown totals (if any) always sort after known totals
    seen_none = False
    for c in s.collections:
        if c.total is None:
            seen_none = True
        else:
            assert not seen_none


def test_reach_counts_the_ferries_as_one_system():
    s = summarize(
        [
            row(
                "SF Bay Ferry",
                None,
                "sfbayferry:7201",
                "sfbayferry:7209",
                "2026-01",
                3,
                "2026-01-02T08:00:00",
            ),
            row(
                "Golden Gate Ferry",
                None,
                "ggferry:LFT",
                "ggferry:SFFT",
                "2026-01",
                2,
                "2026-01-03T08:00:00",
            ),
        ]
    )
    assert s is not None
    [ferry] = s.collections
    assert (ferry.system, ferry.label, ferry.seen, ferry.rides) == (
        "Ferry",
        "Ferry terminals",
        4,
        5,
    )
    assert s.systems == 1
    # Everywhere else they stay apart.
    assert {r.system for r in s.routes} == {"SF Bay Ferry", "Golden Gate Ferry"}
    assert [op for op, _ in s.system_totals] == ["SF Bay Ferry", "Golden Gate Ferry"]


def test_a_ridden_line_gone_from_the_feed_still_counts():
    def muni(route):
        return row("Muni", route, None, None, "2025-12", 1, "2025-12-01T12:00:00")

    (lines,) = summarize([muni("7"), muni("E"), muni("LBUS")]).collections
    assert lines.ridden == {"7", "E"}
    assert lines.total == len(system_lines("Muni")[1]) + 1
