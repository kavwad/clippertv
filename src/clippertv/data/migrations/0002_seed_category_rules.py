"""Seed category_rules with Muni Metro stations, cable car stops and operators.

Frozen copy of the seed that create_tables used to run on every cold start.
Like before, it only fills an empty table.
"""

_MUNI_METRO_STATIONS = [
    "Embarcadero",
    "Montgomery",
    "Powell",
    "Civic Center",
    "Van Ness",
    "Church",
    "Castro",
    "Forest Hill",
    "West Portal",
    "Balboa Park",
    "Sunset Tunnel East",
    "Sunset Tunnel West",
    "Duboce/Church",
    "Duboce/Noe",
    "Carl/Cole",
    "Carl/Hillway",
    "Judah/9th Ave",
    "Judah/19th Ave",
    "Taraval/19th Ave",
    "Taraval/32nd Ave",
    "SF State",
    "Stonestown",
    "Parkmerced",
    "Ocean/San Jose",
    "Ocean/Geneva",
    "4th/King",
    "4th/Brannan",
    "Sunnydale",
    "Bayshore/Arleta",
    "3rd/20th",
    "3rd/Carroll",
]

_CABLE_CAR_STOPS = [
    "Hyde/Beach",
    "Hyde/Lombard",
    "Hyde/Greenwich",
    "Hyde/Union",
    "Hyde/Jackson",
    "Hyde/California",
    "Powell/Market",
    "Powell/Mason",
    "Powell/Hyde",
    "Mason/Washington",
    "Mason/Jackson",
    "California/Van Ness",
    "California/Powell",
    "California/Drumm",
]

_OPERATOR_RULES = [
    ("BART", "", "BART"),
    ("Caltrain", "", "Caltrain"),
    ("AC Transit", "", "AC Transit"),
    ("SamTrans", "", "SamTrans"),
    ("VTA", "", "VTA"),
    ("Golden Gate Transit", "", "Golden Gate Transit"),
    ("WETA", "", "Ferry"),
    ("Golden Gate Ferry", "", "Ferry"),
    ("Muni", "", "Muni Bus"),  # fallback for unrecognized locations
]


def up(conn) -> None:
    """Populate category_rules on a fresh database; leaves existing rules alone."""
    existing = conn.execute("SELECT COUNT(*) FROM category_rules").fetchone()[0]
    if existing > 0:
        return

    rules = list(_OPERATOR_RULES)
    for station in _MUNI_METRO_STATIONS:
        rules.append(("Muni", station, "Muni Metro"))
    for stop in _CABLE_CAR_STOPS:
        rules.append(("Muni", stop, "Cable Car"))

    conn.executemany(
        "INSERT INTO category_rules (operator, location, category) VALUES (?, ?, ?)",
        rules,
    )
