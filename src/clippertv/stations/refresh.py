"""Rebuild the checked-in station files from the public feeds, and check them.

    uv run clippertv-stations refresh   # download feeds, rewrite data/*.csv
    uv run clippertv-stations check     # how many boardings have a distance
    uv run clippertv-stations fares     # charged vs published fares, by month

Run ``refresh`` when an operator changes its stations (a new BART or ferry
stop), review the CSV diff, commit it, and the next rebuild uses it. Each
feed is fetched from its operator; if that fails, from the Mobility Database
mirror of the same feed.
"""

from __future__ import annotations

import argparse
import io
import logging
import sys
import zipfile
from dataclasses import dataclass
from datetime import date

import requests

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
from clippertv.stations.reference import (
    read_list_fares,
    read_stations,
    write_distances,
    write_list_fares,
    write_stations,
)

log = logging.getLogger(__name__)

_MDB = "https://storage.googleapis.com/storage/v1/b/mdb-latest/o/{}.zip?alt=media"


@dataclass(frozen=True)
class Feed:
    system: str
    prefix: str
    url: str
    mirror: str | None
    route_types: tuple[str, ...]  # GTFS route_type values to keep
    fares: bool = True  # whether the feed's fare tables price these routes


FEEDS = (
    Feed(
        "BART",
        "bart",
        "https://www.bart.gov/dev/schedules/google_transit.zip",
        _MDB.format("us-california-bay-area-rapid-transit-bart-gtfs-53"),
        ("1", "2", "12"),  # buses (3) are bus bridges, not stations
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


def _get(url: str) -> bytes:
    resp = requests.get(url, timeout=120)
    resp.raise_for_status()
    return resp.content


def fetch(feed: Feed) -> bytes:
    try:
        return _get(feed.url)
    except requests.RequestException as exc:
        if feed.mirror is None:
            raise
        log.warning("%s: %s; using the Mobility Database mirror", feed.system, exc)
        return _get(feed.mirror)


@dataclass
class Reference:
    stations: list[Station]
    pairs: list[Distance]
    # system -> (feed's first service date, its fares)
    fares: dict[str, tuple[str, list[Fare]]]


def build_reference(gtfs: dict[str, bytes], bay_wheels: bytes | None) -> Reference:
    """Stations, distances and fares from downloaded feeds, keyed by system."""
    stations: list[Station] = list(EXTRA_STATIONS)
    hops: dict[tuple[str, str], float] = {}
    fares: dict[str, tuple[str, list[Fare]]] = {}
    for feed in FEEDS:
        with zipfile.ZipFile(io.BytesIO(gtfs[feed.system])) as zf:
            parsed = GtfsFeed(zf, feed.route_types)
            s, h = read_gtfs(parsed, prefix=feed.prefix, system=feed.system)
            if feed.fares:
                start = parsed.feed_start() or date.today().isoformat()
                fares[feed.system] = (start, read_fares(parsed, prefix=feed.prefix))
        log.info("%s: %d stations, %d hops", feed.system, len(s), len(h))
        stations += s
        hops.update(h)
    by_id = {s.station_id: s for s in stations}
    for a, b in EXTRA_HOPS:
        sa, sb = by_id[a], by_id[b]
        hops[(a, b)] = haversine_km(sa.lat, sa.lon, sb.lat, sb.lon)

    # Distances between the stations one Clipper operator serves: a ferry
    # ride can't start at a BART station.
    pairs: list[Distance] = []
    for systems in SYSTEMS.values():
        if "Bay Wheels" in systems:
            continue  # ~700 docks: bike distances come from coordinates
        group = [s for s in stations if s.system in systems]
        pairs += distances(group, hops)

    if bay_wheels is not None:
        stations += read_gbfs(bay_wheels, prefix="baywheels", system="Bay Wheels")
    return Reference(stations, pairs, fares)


def refresh() -> None:
    gtfs = {feed.system: fetch(feed) for feed in FEEDS}
    try:
        bay_wheels: bytes | None = _get(BAY_WHEELS_URL)
    except requests.RequestException as exc:
        log.warning("Bay Wheels: %s; keeping the stations already checked in", exc)
        bay_wheels = None
    ref = build_reference(gtfs, bay_wheels)
    stations = ref.stations
    if bay_wheels is None:
        stations += [s for s in read_stations() if s.system == "Bay Wheels"]
    write_stations(stations)
    write_distances(ref.pairs)
    log.info("Wrote %d stations and %d station pairs", len(stations), len(ref.pairs))

    list_fares = read_list_fares()
    for system, (start, current) in sorted(ref.fares.items()):
        list_fares, added = add_snapshot(list_fares, system, start, current)
        if added:
            log.warning(
                "%s: new fares, dated %s (the feed's first service day). Check"
                " the agency's announced date and fix effective_from in fares.csv.",
                system,
                start,
            )
    write_list_fares(list_fares)


def check() -> int:
    """Print, per operator, how many boardings join to a station pair."""
    from clippertv.data.db import get_database

    db = get_database()
    resolver = Resolver(read_stations())
    ops = ", ".join(f"'{op}'" for op in SYSTEMS)
    rows = db.execute(
        "SELECT b.operator, b.source, b.location, b.end_location,"
        " b.station_id, b.end_station_id, d.route_km"
        " FROM boardings b LEFT JOIN station_distances d"
        " ON d.from_id = b.station_id AND d.to_id = b.end_station_id"
        f" WHERE b.operator IN ({ops})"
    ).fetchall()
    unmatched: dict[tuple[str, str], int] = {}
    report: dict[str, dict[str, int]] = {}
    for op, source, loc, end, start_id, end_id, km in rows:
        r = report.setdefault(op, {"tapped": 0, "joined": 0, "manual": 0, "no_exit": 0})
        if source == "manual":
            r["manual"] += 1
            continue
        r["tapped"] += 1
        r["joined"] += km is not None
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
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    parser = argparse.ArgumentParser(prog="clippertv-stations")
    parser.add_argument("command", choices=("refresh", "check", "fares"))
    args = parser.parse_args(argv)
    if args.command == "refresh":
        refresh()
        return 0
    return fares_check() if args.command == "fares" else check()


if __name__ == "__main__":
    sys.exit(main())
