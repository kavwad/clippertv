"""Bus, Metro and streetcar lines by operator: ``data/lines.csv``.

``clippertv-stations refresh`` (or ``lines``) fills it from each agency's GTFS
``routes.txt``; the code reads it for line names ("7 Haight/Noriega") and for
how many lines a system runs ("41 of 65"). Lines an agency stops publishing
stay in the file marked inactive, so old rides keep their names.
"""

from __future__ import annotations

import csv
import io
import re
import zipfile
from collections.abc import Iterable
from dataclasses import dataclass, replace
from functools import cache
from pathlib import Path

from clippertv.stations.gtfs import GtfsFeed
from clippertv.stations.gtfs import _rows as _gtfs_rows
from clippertv.stations.reference import DATA_DIR

LINES_CSV = DATA_DIR / "lines.csv"
_COLS = ("operator", "code", "name", "active")


@dataclass(frozen=True)
class Line:
    operator: str  # as ``derive.modes.operator`` names it
    code: str  # route_short_name, the code Clipper records ("7", "NX")
    name: str  # route_long_name, cleaned up; "" when it only repeats the code
    active: bool = True  # in the agency's current feed

    @property
    def counted(self) -> bool:
        """Whether the line counts toward the system's total.

        Left out: lines gone from the feed, Muni's rail-replacement buses
        ("LBUS") and school trips, which most riders can't take.
        """
        return (
            self.active
            and not self.code.endswith("BUS")
            and not _SCHOOL.search(self.name)
        )


_SCHOOL = re.compile(
    r"\b(school|schools|HS|MS|elementary|middle|tripper|academy)\b", re.I
)
# Names that read badly as published, spelled the way Clipper's ride CSV
# spells them where it names the line.
NAME_FIXES = {
    ("Muni", "33"): "Ashbury/18th Street",
    ("Muni", "91"): "3rd/19th Avenue Owl",
    ("Muni", "CA"): "California Street",
    ("Muni", "PH"): "Powell/Hyde",
    ("Muni", "PM"): "Powell/Mason",
    ("Muni", "KBUS"): "Ingleside Bus",
    ("Muni", "LOWL"): "Taraval Owl",
    ("Muni", "NOWL"): "Judah Owl",
    ("Muni", "T"): "Third Street",
    ("Muni", "TBUS"): "Third Street Bus",
}
_KEEP_UPPER = {"BART", "AM", "PM", "SFO", "UC", "SF"}


def _word(w: str) -> str:
    if w in _KEEP_UPPER or not w.isupper():
        return w
    w = w[:1] + w[1:].lower()  # "46TH" -> "46th", not "46Th"
    if w.startswith("O'") and len(w) > 2:
        w = "O'" + w[2:].capitalize()
    return w


def clean_name(operator: str, code: str, name: str) -> str:
    """Tidy a GTFS route_long_name for display.

    All-caps names get title case, with "-" as "/" ("HAIGHT-NORIEGA" ->
    "Haight/Noriega"); a leading copy of the code is dropped ("M OCEAN VIEW");
    a name that only repeats the code ("Route 2") becomes "".
    """
    if (operator, code) in NAME_FIXES:
        return NAME_FIXES[(operator, code)]
    name = " ".join(name.split())
    if name.upper().startswith(code.upper() + " "):
        name = name[len(code) + 1 :]
    if name.lower() in (code.lower(), f"route {code}".lower(), ""):
        return ""
    if name.isupper():
        name = re.sub(r"\s*-\s*", "/", name)
        name = " ".join("/".join(map(_word, w.split("/"))) for w in name.split())
    return name


def read_routes(data: bytes, operator: str, route_types: Iterable[str]) -> list[Line]:
    """The lines in one GTFS feed of the given route types."""
    keep = set(route_types)
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        text = io.TextIOWrapper(zf.open("routes.txt"), encoding="utf-8-sig")
        rows = [
            {k.strip(): (v or "").strip() for k, v in r.items()}
            for r in csv.DictReader(text)
        ]
    lines: dict[str, Line] = {}
    for r in rows:
        code = r.get("route_short_name", "").upper()
        if r.get("route_type") not in keep or not code or code in lines:
            continue
        name = clean_name(operator, code, r.get("route_long_name", ""))
        lines[code] = Line(operator, code, name)
    return list(lines.values())


def merge(old: Iterable[Line], fresh: dict[str, list[Line]]) -> list[Line]:
    """Replace each refreshed operator's lines, keeping the ones it dropped
    as inactive; operators not refreshed keep what they had."""
    out = {(ln.operator, ln.code): ln for ln in old}
    for op, lines in fresh.items():
        for key, ln in out.items():
            if ln.operator == op:
                out[key] = replace(ln, active=False)
        out.update({(ln.operator, ln.code): ln for ln in lines})
    return list(out.values())


def read_lines(path: Path = LINES_CSV) -> list[Line]:
    with path.open(newline="", encoding="utf-8") as f:
        return [
            Line(r["operator"], r["code"], r["name"], r["active"] == "1")
            for r in csv.DictReader(f)
        ]


def write_lines(lines: Iterable[Line], path: Path = LINES_CSV) -> None:
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(_COLS)
        for ln in sorted(lines, key=_sort_key):
            w.writerow((ln.operator, ln.code, ln.name, int(ln.active)))


def _sort_key(ln: Line) -> tuple[str, int, str]:
    digits = re.match(r"\d+", ln.code)
    return (ln.operator, int(digits.group()) if digits else 10**6, ln.code)


@cache
def lines_by_code() -> dict[tuple[str, str], Line]:
    """(operator, code) -> Line, from the checked-in file."""
    return {(ln.operator, ln.code): ln for ln in read_lines()}


# --- Train and ferry lines, by the stations they stop at ---

STATION_LINES_CSV = DATA_DIR / "station_lines.csv"
_STATION_LINE_COLS = ("station_id", "line", "color")


@dataclass(frozen=True)
class StationLine:
    """A line (BART Yellow, the Vallejo ferry) and one station it stops at.

    Clipper records only where a train ride began and ended, not which line
    it took; the lines that stop at both ends are the ones it could have.
    """

    station_id: str
    line: str
    color: str  # "#ffff33"


# BART's map colors; its feed's route_color uses pure web colors (#ff0000,
# #ffff33) that look harsh next to them.
BART_MAP_COLORS = {
    "Red": "#ed1c24",
    "Yellow": "#ffe800",
    "Orange": "#faa61a",
    "Green": "#4db848",
    "Blue": "#00aeef",
}


def read_feed_lines(feed: GtfsFeed, prefix: str) -> list[StationLine]:
    """Each colored route's stations. BART names routes by color and
    direction ("Yellow-S"); one line is kept per color."""
    out: dict[tuple[str, str], StationLine] = {}
    routes = {r["route_id"]: r for r in _gtfs_rows(feed.zf, "routes.txt")}
    for route_id, _, seq in feed.patterns:
        r = routes[route_id]
        color = r.get("route_color", "").lower()
        if not color:
            continue
        short = r.get("route_short_name", "")
        if prefix == "bart":
            name = short.split("-")[0]
        else:
            name = r.get("route_long_name") or short
        hex_color = (
            BART_MAP_COLORS.get(name, f"#{color}") if prefix == "bart" else f"#{color}"
        )
        for stop in seq:
            sid = f"{prefix}:{feed.station_of(stop)}"
            out[(name, sid)] = StationLine(sid, name, hex_color)
    return list(out.values())


def read_station_lines(path: Path = STATION_LINES_CSV) -> list[StationLine]:
    if not path.exists():
        return []
    with path.open(newline="", encoding="utf-8") as f:
        return [
            StationLine(r["station_id"], r["line"], r["color"])
            for r in csv.DictReader(f)
        ]


def write_station_lines(
    lines: Iterable[StationLine], path: Path = STATION_LINES_CSV
) -> None:
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(_STATION_LINE_COLS)
        for x in sorted(
            lines, key=lambda x: (x.station_id.partition(":")[0], x.line, x.station_id)
        ):
            w.writerow((x.station_id, x.line, x.color))


@cache
def _lines_at() -> dict[str, dict[str, str]]:
    """station id -> {line: color}, in the file's order."""
    at: dict[str, dict[str, str]] = {}
    for x in read_station_lines():
        at.setdefault(x.station_id, {})[x.line] = x.color
    return at


@dataclass(frozen=True)
class LineBadge:
    """How a line is drawn: a colored tile with a letter or two, so it reads
    without telling colors apart."""

    line: str  # "Yellow", "Oakland & Alameda"
    color: str
    text: str  # "Y", "OA"
    dark_text: bool  # dark letters on a light tile (yellow), white otherwise


def _badge_text(line: str) -> str:
    words = [w for w in re.split(r"[\s&/-]+", line) if w[:1].isupper()]
    return "".join(w[0] for w in words)[:3] or line[:1].upper()


def _is_light(color: str) -> bool:
    r, g, b = (int(color[i : i + 2], 16) / 255 for i in (1, 3, 5))
    return 0.299 * r + 0.587 * g + 0.114 * b > 0.6


def lines_between(a: str, b: str) -> list[LineBadge]:
    """The lines that stop at both stations."""
    at_b = _lines_at().get(b, {})
    return [
        LineBadge(ln, c, _badge_text(ln), _is_light(c))
        for ln, c in _lines_at().get(a, {}).items()
        if ln in at_b
    ]
