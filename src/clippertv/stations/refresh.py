"""Rebuild the checked-in station files from the public feeds, and check them.

    uv run clippertv-stations refresh   # download feeds, rewrite data/*.csv
    uv run clippertv-stations check     # how many boardings have a distance
    uv run clippertv-stations fares     # charged vs published fares, by month
    uv run clippertv-stations lines     # download bus feeds, rewrite data/lines.csv

Run ``refresh`` when an operator changes its stations (a new BART or ferry
stop), review the CSV diff, commit it, and the next rebuild uses it. Each
feed is fetched from its operator; if that fails, from the Mobility Database
mirror of the same feed.
"""

from __future__ import annotations

import argparse
import io
import os
import sys
import zipfile
from dataclasses import dataclass, replace
from datetime import date

import requests

from clippertv import logs
from clippertv.stations.aliases import SYSTEMS, Resolver
from clippertv.stations.fares import FareTable, add_snapshot, charged_matches
from clippertv.stations.gtfs import (
    Distance,
    Fare,
    GtfsFeed,
    Station,
    distances,
    haversine_km,
    read_fares,
    read_gbfs,
    read_gtfs,
)
from clippertv.stations.lines import (
    Line,
    StationLine,
    merge,
    read_feed_lines,
    read_lines,
    read_routes,
    write_lines,
    write_station_lines,
)
from clippertv.stations.reference import (
    read_distances,
    read_list_fares,
    read_stations,
    write_distances,
    write_list_fares,
    write_stations,
)

_MDB = "https://storage.googleapis.com/storage/v1/b/mdb-latest/o/{}.zip?alt=media"


@dataclass(frozen=True)
class Feed:
    system: str
    prefix: str
    url: str
    mirror: str | None
    route_types: tuple[str, ...]  # GTFS route_type values to keep
    fares: bool = True  # whether the feed's fare tables price these routes
    lines: bool = False  # whether its routes are colored lines worth naming


FEEDS = (
    Feed(
        "BART",
        "bart",
        "https://www.bart.gov/dev/schedules/google_transit.zip",
        _MDB.format("us-california-bay-area-rapid-transit-bart-gtfs-53"),
        ("1", "2", "12"),  # buses (3) are bus bridges, not stations
        lines=True,
    ),
    Feed(
        "Caltrain",
        "caltrain",
        "https://data.trilliumtransit.com/gtfs/caltrain-ca-us/caltrain-ca-us.zip",
        _MDB.format("us-california-caltrain-gtfs-54"),
        ("2",),
    ),
    Feed(
        "SF Bay Ferry",
        "sfbayferry",
        "https://gtfs.sfbayferry.com/gtfs.zip",
        _MDB.format(
            "us-california-san-francisco-bay-area-water-emergency-"
            "transportation-authority-gtfs-3143"
        ),
        ("4",),
    ),
    Feed(
        "Golden Gate Ferry",
        "ggferry",
        "https://realtime.goldengate.org/gtfsstatic/GTFSTransitData.zip",
        _MDB.format("us-california-golden-gate-transit-gtfs-67"),
        ("4",),  # the same feed has Golden Gate Transit's buses
        fares=False,  # its fare zones are the buses'; ferry fares aren't in it
    ),
)

BAY_WHEELS_URL = "https://gbfs.lyft.com/gbfs/2.3/bay/en/station_information.json"

# Stops no feed has. The Treasure Island ferry (to the Ferry Building) is
# run for the island's mobility agency and publishes no GTFS.
EXTRA_STATIONS = (
    Station(
        "tiferry:terminal",
        "Treasure Island Ferry",
        "Treasure Island Ferry Terminal",
        37.816741,
        -122.372215,
        "terminal",
    ),
)
EXTRA_HOPS = (("sfbayferry:7201", "tiferry:terminal"),)  # measured straight


@dataclass(frozen=True)
class LineFeed:
    operator: str  # as derive.modes.operator names it
    mirror: str  # the feed's name in the Mobility Database mirror
    route_types: tuple[str, ...] = ("3",)  # buses
    mdb_id: str | None = None  # a newer feed than the mirror's, via the API


# Feeds for the line list. Rail and ferry lines are left out: those rides
# are counted by station. Agencies with no feed found (Vacaville City Coach,
# Dumbarton Express) get codes without names.
LINE_FEEDS = (
    LineFeed(
        "Muni",
        "us-california-san-francisco-municipal-transportation-agency-sfmta-gtfs-50",
        ("0", "3", "5"),  # Metro and streetcars, buses, cable cars
    ),
    LineFeed(
        "AC Transit",
        "us-california-alameda-contra-costa-transit-district-ac-transit-gtfs-1244",
        mdb_id="mdb-2455",  # the mirror's copy stopped updating in 2025
    ),
    LineFeed(
        "SamTrans",
        "us-california-san-mateo-county-transit-district-samtrans-gtfs-49",
        mdb_id="mdb-2708",
    ),
    LineFeed("Golden Gate Transit", "us-california-golden-gate-transit-gtfs-67"),
    LineFeed("Marin Transit", "us-california-marin-transit-gtfs-2937"),
    LineFeed(
        "VTA", "us-california-santa-clara-valley-transportation-authority-vta-gtfs-57"
    ),
    LineFeed("County Connection", "us-california-county-connection-gtfs-2421"),
    LineFeed("Tri Delta Transit", "us-california-tri-delta-transit-gtfs-1323"),
    LineFeed("WestCAT", "us-california-westcat-gtfs-78"),
    LineFeed("SolTrans", "us-california-soltrans-gtfs-80"),
    LineFeed(
        "Wheels", "us-california-livermore-amador-valley-transit-authority-gtfs-64"
    ),
    LineFeed("Petaluma Transit", "us-california-petaluma-transit-gtfs-72"),
    LineFeed("Union City Transit", "us-california-union-city-transit-gtfs-628"),
    LineFeed("VINE", "us-california-vine-transit-gtfs-1288"),
    LineFeed("FAST", "us-california-fairfield-and-suisun-transit-fast-transit-gtfs-76"),
    LineFeed("Santa Rosa CityBus", "us-california-santa-rosa-citybus-gtfs-1986"),
    LineFeed(
        "Sonoma County Transit", "us-california-sonoma-county-transit-sct-gtfs-70"
    ),
)
_MDB_API = "https://api.mobilitydatabase.org/v1"


def _get(url: str) -> bytes:
    resp = requests.get(url, timeout=120)
    resp.raise_for_status()
    return resp.content


def fetch(feed: Feed) -> bytes:
    """The feed's zip from its agency, or from the mirror when that fails."""
    try:
        return _get(feed.url)
    except requests.RequestException as exc:
        if feed.mirror is None:
            raise
        _feed(feed.system, source="mirror", error=logs.describe(exc))
        return _get(feed.mirror)


def _mdb_latest(mdb_id: str, refresh_token: str) -> str:
    """The newest dataset's URL for a Mobility Database feed."""
    resp = requests.post(
        f"{_MDB_API}/tokens", json={"refresh_token": refresh_token}, timeout=30
    )
    resp.raise_for_status()
    headers = {"Authorization": f"Bearer {resp.json()['access_token']}"}
    resp = requests.get(f"{_MDB_API}/gtfs_feeds/{mdb_id}", headers=headers, timeout=30)
    resp.raise_for_status()
    return resp.json()["latest_dataset"]["hosted_url"]


def fetch_line_feed(feed: LineFeed) -> bytes:
    """The feed from the Mobility Database: its newest dataset when the API
    is reachable (MOB_REFRESH_TOKEN set), the mirror's copy otherwise."""
    token = os.environ.get("MOB_REFRESH_TOKEN")
    if feed.mdb_id and token:
        try:
            return _get(_mdb_latest(feed.mdb_id, token))
        except (requests.RequestException, KeyError) as exc:
            _feed(feed.operator, source="mirror", error=logs.describe(exc))
    elif feed.mdb_id:
        # The mirror's copy may be old; set MOB_REFRESH_TOKEN (a Mobility
        # Database refresh token) to read the newest feed.
        _feed(feed.operator, source="mirror", reason="no MOB_REFRESH_TOKEN")
    return _get(_MDB.format(feed.mirror))


def refresh_lines() -> None:
    """Rewrite data/lines.csv from the bus feeds; a feed that fails to
    download keeps its operator's lines as they were."""
    fresh: dict[str, list[Line]] = {}
    for feed in LINE_FEEDS:
        try:
            data = fetch_line_feed(feed)
            fresh[feed.operator] = read_routes(data, feed.operator, feed.route_types)
        except (requests.RequestException, KeyError, zipfile.BadZipFile) as exc:
            _feed(feed.operator, kept=True, error=logs.describe(exc))
            continue
        _feed(feed.operator, lines=len(fresh[feed.operator]))
    lines = merge(read_lines(), fresh)
    write_lines(lines)
    logs.annotate(lines=len(lines))


@dataclass
class Reference:
    stations: list[Station]
    pairs: list[Distance]
    # system -> (feed's first service date, its fares)
    fares: dict[str, tuple[str, list[Fare]]]
    station_lines: list[StationLine]


def build_reference(gtfs: dict[str, bytes], bay_wheels: bytes | None) -> Reference:
    """Stations, distances and fares from downloaded feeds, keyed by system."""
    stations: list[Station] = list(EXTRA_STATIONS)
    hops: dict[tuple[str, str], float] = {}
    fares: dict[str, tuple[str, list[Fare]]] = {}
    station_lines: list[StationLine] = []
    for feed in FEEDS:
        with zipfile.ZipFile(io.BytesIO(gtfs[feed.system])) as zf:
            parsed = GtfsFeed(zf, feed.route_types)
            s, h = read_gtfs(parsed, prefix=feed.prefix, system=feed.system)
            if feed.fares:
                start = parsed.feed_start() or date.today().isoformat()
                fares[feed.system] = (start, read_fares(parsed, prefix=feed.prefix))
            if feed.lines:
                station_lines += read_feed_lines(parsed, feed.prefix)
        _feed(feed.system, stations=len(s), hops=len(h))
        stations += s
        hops.update(h)
    by_id = {s.station_id: s for s in stations}
    for a, b in EXTRA_HOPS:
        sa, sb = by_id[a], by_id[b]
        hops[(a, b)] = haversine_km(sa.lat, sa.lon, sb.lat, sb.lon)

    # Distances between the stations one Clipper operator serves: a ferry
    # ride can't start at a BART station. Operators can share a station
    # (Treasure Island's ferry docks at SF Bay Ferry's Ferry Building), so a
    # pair two of them list is kept once.
    by_pair: dict[tuple[str, str], Distance] = {}
    for systems in SYSTEMS.values():
        if "Bay Wheels" in systems:
            continue  # ~700 docks: bike distances come from coordinates
        group = [s for s in stations if s.system in systems]
        for d in distances(group, hops):
            by_pair.setdefault((d.from_id, d.to_id), d)
    pairs = list(by_pair.values())

    if bay_wheels is not None:
        stations += read_gbfs(bay_wheels, prefix="baywheels", system="Bay Wheels")
    return Reference(stations, pairs, fares, station_lines)


def keep_retired(
    stations: list[Station], before: list[Station]
) -> tuple[list[Station], set[str]]:
    """The fresh stations plus every checked-in one the feeds no longer list,
    kept as inactive; and the ids of those retired ones. A station that comes
    back is active again."""
    listed = {s.station_id for s in stations}
    retired = [replace(s, active=False) for s in before if s.station_id not in listed]
    return stations + retired, {s.station_id for s in retired}


def refresh() -> None:
    """Rewrite the station, distance and fare files from the agencies' feeds."""
    gtfs = {feed.system: fetch(feed) for feed in FEEDS}
    try:
        bay_wheels: bytes | None = _get(BAY_WHEELS_URL)
    except requests.RequestException as exc:
        _feed("Bay Wheels", kept=True, error=logs.describe(exc))
        bay_wheels = None
    ref = build_reference(gtfs, bay_wheels)
    stations = ref.stations
    before = read_stations()
    if bay_wheels is None:
        stations += [s for s in before if s.system == "Bay Wheels"]
    stations, gone = keep_retired(stations, before)
    write_stations(stations)
    # A retired station keeps its distances, so older rides keep theirs.
    write_distances(
        ref.pairs
        + [d for d in read_distances() if d.from_id in gone or d.to_id in gone]
    )
    write_station_lines(ref.station_lines)
    logs.annotate(stations=len(stations), station_pairs=len(ref.pairs))

    list_fares = read_list_fares()
    for system, (start, current) in sorted(ref.fares.items()):
        list_fares, added = add_snapshot(list_fares, system, start, current)
        if added:
            # Dated by the feed's first service day: check the agency's
            # announced date and fix effective_from in fares.csv.
            _feed(system, new_fares_from=start)
    write_list_fares(list_fares)
    refresh_lines()


def check() -> int:
    """Print, per operator, how many boardings join to a station pair."""
    from clippertv.data.db import get_database

    db = get_database()
    resolver = Resolver(read_stations())
    ops = ", ".join(f"'{op}'" for op in SYSTEMS)
    # Pairs are listed one way round in the file.
    routed = {
        frozenset((d.from_id, d.to_id))
        for d in read_distances()
        if d.route_km is not None
    }
    rows = db.execute(
        "SELECT operator, source, location, end_location, station_id,"
        f" end_station_id FROM boardings WHERE operator IN ({ops})"
    ).fetchall()
    unmatched: dict[tuple[str, str], int] = {}
    report: dict[str, dict[str, int]] = {}
    for op, source, loc, end, start_id, end_id in rows:
        r = report.setdefault(op, {"tapped": 0, "joined": 0, "manual": 0, "no_exit": 0})
        if source == "manual":
            r["manual"] += 1
            continue
        r["tapped"] += 1
        r["joined"] += frozenset((start_id, end_id)) in routed
        r["no_exit"] += end_id is None and not end
        for text, sid in ((loc, start_id), (end, end_id)):
            if text and sid is None and resolver.station(op, text) is None:
                unmatched[(op, text)] = unmatched.get((op, text), 0) + 1
    for op, r in sorted(report.items()):
        pct = 100 * r["joined"] / r["tapped"] if r["tapped"] else 0.0
        print(
            f"{op}: {r['joined']}/{r['tapped']} tapped boardings have a route"
            f" distance ({pct:.1f}%); {r['no_exit']} have no exit recorded;"
            f" {r['manual']} hand-entered rides have no stations"
        )
    for (op, text), n in sorted(unmatched.items()):
        print(f"  unmatched {op}: {text!r} x{n}")
    return 0


def fares_check() -> int:
    """Print, per operator and month, how many charged fares match the list.

    A month where most rides stop matching is where an agency changed its
    fares; that's the date a snapshot should start from.
    """
    from clippertv.data.db import get_database

    table = FareTable(read_list_fares())
    rows = (
        get_database()
        .execute(
            "SELECT operator, substr(ts, 1, 7), substr(ts, 1, 10), station_id,"
            " end_station_id, fare FROM boardings"
            " WHERE station_id IS NOT NULL AND end_station_id IS NOT NULL"
            " ORDER BY ts"
        )
        .fetchall()
    )
    counts: dict[tuple[str, str], list[int]] = {}
    for op, month, day, a, b, fare in rows:
        listed = table.price(a, b, date.fromisoformat(day))
        if listed is None:
            continue
        c = counts.setdefault((op, month), [0, 0])
        c[0] += 1
        c[1] += charged_matches(fare, listed, op)
    for (op, month), (n, ok) in sorted(counts.items()):
        print(f"{op} {month}: {ok}/{n} charged the list fare")
    return 0


def main(argv: list[str] | None = None) -> int:
    logs.configure("stations")
    parser = argparse.ArgumentParser(prog="clippertv-stations")
    parser.add_argument("command", choices=("refresh", "lines", "check", "fares"))
    args = parser.parse_args(argv)
    if args.command == "refresh":
        with logs.event("stations.refresh"):
            refresh()
        return 0
    if args.command == "lines":
        with logs.event("stations.lines"):
            refresh_lines()
        return 0
    return fares_check() if args.command == "fares" else check()


def _feed(name: str, **fields: object) -> None:
    """Note what happened to one feed on the refresh's event."""
    ev = logs.current()
    if ev is not None:
        ev.setdefault("feeds", {}).setdefault(name, {}).update(fields)
        if "error" in fields:
            logs.warn()


if __name__ == "__main__":
    sys.exit(main())
