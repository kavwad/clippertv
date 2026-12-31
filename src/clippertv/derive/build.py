"""Raw source rows -> boardings, purchases and monthly totals.

Pure functions, no database: ``rebuild.py`` reads the raw tables, calls
``build()`` and writes the results.

Where sources overlap, each boarding is counted once:

1. Card Transaction History statements are taken whole. They have every tap
   to the second, exit rebates and the balance after each row.
2. A ride-CSV row is kept unless the same card's statement has a boarding
   within 3 minutes. Matching is one to one, so two real taps a minute apart
   both survive.
3. A monthly-statement row is kept unless one of the owner's statement or CSV
   boardings is within 3 minutes. These rows name no card, so they are
   matched against all of the owner's cards.
   Contactless bank-card rows (uploaded by the rider) are taken whole: no
   other source has those taps.
4. Hand-entered rides are added next. Two lists of them (the manual_trips
   table and old monthly statements) can hold the same ride, so per owner,
   day and mode the larger count wins. A manual Caltrain, BART or ferry ride
   on a day with a tapped ride of that operator is taken to be that ride.

5. Lyft Bike rides overlap no Clipper source. Each ride in a rider's Lyft
   data download is one boarding; a receipt that starts within 3 minutes of
   its unlock (or of its reservation: a reserved ride's receipt shows the
   reservation time) gives it a cost and station names, a ride as long as the
   receipt says going first. The download also lists the rides of friends on
   a group ride; a friend's receipt takes theirs out. Rides outside the Bay
   Area are left out before this step (``rebuild.py``). A receipt matching
   no download ride, such as a ride newer than the download, is a boarding
   of its own; one forwarded twice counts once. A ride with no receipt gets
   an estimate (``bike_prices``) at the rate on the rider's receipt nearest
   in time (within 60 days, under the same price list), else the published
   rate for a member or not, and is marked ``fare_estimated``. Bike rides belong to a
   person, not a card, so they sit under a per-user account key
   (``bike_account``). Each bike ride is a journey of its own: a second
   ride soon after is a new trip, not a transfer. Receipt places are tidied
   for display ("VIRTUAL STATION: X" -> "X", a full street address -> its
   street line).

Passes and reloads bought since December 2025 come from Clipper's order
history (``from_orders``). A month of CSV rides on a monthly pass that no
purchase of that system covers (see ``inferred_passes``) gets one pass
purchase priced from published prices (``passes.py``): the CSV never shows the
sale. So does each 31 days ridden on a 31-day pass.

Exit taps are not boardings: their charge or rebate goes to the entry they
close. A rebate Clipper booked late ("Missing Credit Transaction" from MTC)
goes to the entry it refunds (``_credited_entry``). Fares paid from a BART
high-value-discount purse cost 60/64 of face.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from hashlib import blake2b

from clippertv.derive.bike_prices import (
    BikeRate,
    estimate,
    minutes_billed,
    published_rate,
)
from clippertv.derive.modes import (
    CALTRAIN_STATIONS,
    FERRIES,
    GG_FERRY,
    LYFT_BIKE,
    MUNI_BUS,
    OPERATORS,
    SF_BAY_FERRY,
    SUBWAY_STATIONS,
    TI_FERRY,
    csv_bus_route,
    csv_muni_route,
    line_code,
    manual_mode,
    mode,
    operator,
)
from clippertv.derive.passes import (
    is_cash,
    is_pass,
    is_sale,
    ordered_products,
    pass_days,
    pass_price,
)

MATCH_WINDOW = timedelta(minutes=3)
JOURNEY_WINDOW = timedelta(minutes=120)
REBATE_WINDOW = timedelta(hours=4)
CREDIT_WINDOW = timedelta(days=60)  # a late-booked rebate reaches back this far
RATE_WINDOW = timedelta(days=60)  # a receipt this close prices a ride without one
HVD_RATE = 60 / 64
_TAPPED_MANUAL = {"Caltrain", "BART", *FERRIES}


# --- Inputs (one per raw row) ---


@dataclass(frozen=True)
class CsvRow:
    trip_id: str
    account_number: str
    start: datetime
    end: datetime | None
    start_location: str | None
    end_location: str | None
    fare: float | None
    operator: str | None
    pass_type: str | None


@dataclass(frozen=True)
class StatementRow:
    id: int
    account_number: str
    ts: datetime
    txn_type: str
    participant: str
    product: str
    location: str
    route: str
    txn_value: str


@dataclass(frozen=True)
class MonthlyRow:
    id: int
    account_number: str
    ts: datetime
    txn_type: str
    location: str
    route: str
    product: str
    debit: str
    credit: str
    manual_category: str | None


@dataclass(frozen=True)
class ManualRow:
    id: int
    account_number: str
    day: date
    operator: str


@dataclass(frozen=True)
class BikeRide:
    user_id: str
    receipt: str
    start: datetime
    start_location: str | None
    end_location: str | None
    cost: float  # before Lyft Pass credits, like a Clipper fare paid pre-tax
    rate: BikeRate | None = None  # its ride line's rate, to price rides near it
    minutes: int | None = None  # billed riding time
    # A friend's fare on a group ride the rider paid for: the purchase's ref.
    # It's spend, not one of the rider's rides.
    guest_ref: str | None = None


@dataclass(frozen=True)
class BikeTrip:
    """A ride in a Lyft data download, its ends snapped to docks."""

    user_id: str
    id: int
    start: datetime  # unlock, local
    reserved: datetime | None
    end: datetime | None  # drop-off
    start_station: str | None  # nearest dock's station id
    end_station: str | None
    start_name: str | None  # that dock's name
    end_name: str | None


@dataclass(frozen=True)
class BikeMembership:
    """A Lyft Bike charge that isn't a ride: a membership (a pass), or an
    adjustment such as a cancelled reservation."""

    user_id: str
    ref: str
    ts: datetime
    product: str
    amount: float
    kind: str = "pass"


@dataclass(frozen=True)
class OrderRow:
    """A row of Clipper's order history: something bought for a card."""

    id: int
    account_number: str
    ts: datetime
    order_type: str
    products: str  # "Cash Value; "
    status: str
    amount: float | None


BIKE_ACCOUNT_PREFIX = "lyftbike:"
# Lyft Bike charges that are spend but not rides (purchases.product).
BIKE_RESERVATION = "Lyft Bike reservation"  # held, then cancelled
BIKE_GUEST_RIDE = "Lyft Bike guest ride"  # a friend's fare on a group ride


def bike_account(user_id: str) -> str:
    """Account key for a user's Lyft Bike rides in the derived tables."""
    return f"{BIKE_ACCOUNT_PREFIX}{user_id}"


# --- Outputs ---


@dataclass
class Boarding:
    account_number: str
    owner: str
    ts: datetime
    operator: str
    mode: str
    location: str | None
    route: str | None
    fare: float
    source: str  # csv | bankcard | statement | monthly | manual | lyft
    source_ref: str
    end_location: str | None = None
    journey: int = 0
    # Not the first ride of its journey, and not the first on its operator.
    transfer: bool = False
    operator_seen: bool = False
    # Set where a source knows the stations; otherwise resolved from names.
    station_id: str | None = None
    end_station_id: str | None = None
    fare_estimated: bool = False  # a Lyft Bike ride priced without a receipt


@dataclass
class Purchase:
    account_number: str
    owner: str
    ts: datetime
    kind: str  # pass | reload | bart hvd | adjustment | refund
    product: str
    amount: float
    category: str
    source: str
    source_ref: str


@dataclass
class MonthTotal:
    boardings: int = 0
    journeys: int = 0
    fares: float = 0.0
    passes: float = 0.0
    adjustments: float = 0.0


@dataclass
class Built:
    boardings: list[Boarding] = field(default_factory=list)
    purchases: list[Purchase] = field(default_factory=list)
    totals: dict[tuple[str, str, str], MonthTotal] = field(default_factory=dict)


# --- Helpers ---


def money(text: str | None) -> float:
    """'$2.50' / '(4.20)' / '' -> 2.5 / -4.2 / 0.0."""
    s = (text or "").replace("$", "").replace(",", "").strip()
    if not s:
        return 0.0
    negative = s.startswith("(") and s.endswith(")")
    value = float(s.strip("()"))
    return -value if negative else value


def _rate(product: str | None) -> float:
    return HVD_RATE if "HVD" in (product or "") else 1.0


def _match(
    kept: Sequence[datetime], candidates: Sequence[datetime], window: timedelta
) -> set[int]:
    """Indexes of candidates paired one to one with a kept time within window.

    Walking both lists in time order and pairing each candidate with the
    earliest kept time still in reach gives the most pairs possible.
    """
    times = sorted(kept)
    order = sorted(range(len(candidates)), key=lambda k: candidates[k])
    matched = set()
    j = 0
    for i in order:
        t = candidates[i]
        while j < len(times) and times[j] < t - window:
            j += 1
        if j < len(times) and times[j] <= t + window:
            matched.add(i)
            j += 1
    return matched


# --- Per source ---


def _credited_entry(
    unexited: list[Boarding], at: datetime, value: float
) -> Boarding | None:
    """The ride a late-booked ``Missing Credit`` refunds, if one fits.

    Caltrain and ferries charge the maximum fare at entry. When the card's
    exit rebate never reached Clipper, the statement shows the entry alone
    and a "Missing Credit Transaction" from MTC days or weeks later. It goes
    to the oldest entry still lacking an exit, on that card, within
    ``CREDIT_WINDOW``, whose fare covers it: Clipper books these in order.
    """
    for b in unexited:
        fits = b.end_location is None and b.fare >= value - 0.005
        if fits and at - CREDIT_WINDOW <= b.ts <= at:
            return b
    return None


def from_statements(
    rows: Iterable[StatementRow], owners: dict[str, str]
) -> tuple[list[Boarding], list[Purchase]]:
    """Rides and purchases from Card Transaction History rows, exits folded in."""
    boardings: list[Boarding] = []
    purchases: list[Purchase] = []
    by_account: dict[str, list[StatementRow]] = defaultdict(list)
    for r in rows:
        by_account[r.account_number].append(r)

    for account, card_rows in by_account.items():
        owner = owners.get(account, account)
        open_entry: dict[str, Boarding] = {}  # participant -> its open entry
        last: dict[str, Boarding] = {}  # operator -> latest boarding
        rebated: set[int] = set()
        unexited: list[Boarding] = []  # entries with no exit row, oldest first
        for r in sorted(card_rows, key=lambda x: (x.ts, x.id)):
            op = operator(r.participant)
            value = money(r.txn_value) * _rate(r.product)
            t = r.txn_type
            ref = f"statement:{r.id}"
            if t in ("Single Journey", "Entry Tag"):
                b = Boarding(
                    account,
                    owner,
                    r.ts,
                    op,
                    mode(op, r.route, r.location, value),
                    r.location or None,
                    r.route or None,
                    value,
                    "statement",
                    ref,
                )
                boardings.append(b)
                last[op] = b
                if t == "Entry Tag":
                    open_entry[r.participant] = b
                    unexited.append(b)
            elif t.startswith("Exit Tag"):
                b = open_entry.pop(r.participant, None)
                if b is None:
                    purchases.append(
                        Purchase(
                            account,
                            owner,
                            r.ts,
                            "adjustment",
                            "orphan exit",
                            value,
                            mode(op, None, None, None),
                            "statement",
                            ref,
                        )
                    )
                    continue
                b.fare += value
                b.end_location = r.location or None
                if "eCash Rebate" in t:  # pass covered it: max fare refunded
                    b.fare = 0.0
            elif t == "Rebate on Exit Tag":
                # Caltrain and ferries charge the maximum fare at entry and
                # print the refund at exit, often with no Exit Tag row.
                # The open entry, else the operator's latest boarding; either
                # way only one from the last few hours, and rebated once.
                b = open_entry.pop(r.participant, None) or last.get(op)
                if b is None or r.ts - b.ts > REBATE_WINDOW or id(b) in rebated:
                    continue
                rebated.add(id(b))
                b.fare -= value
                b.end_location = b.end_location or r.location or None
            elif t.startswith("Missing Credit") and (
                b := _credited_entry(unexited, r.ts, value)
            ):
                # A rebate the card paid at the time (its balance shows it)
                # but Clipper booked days later: it belongs to that ride.
                unexited.remove(b)
                b.fare -= value
            elif t.startswith(("Missing Debit", "Missing Credit")) or (
                t == "Card Fee Transaction"
            ):
                sign = -1 if t.startswith("Missing Credit") else 1
                purchases.append(
                    Purchase(
                        account,
                        owner,
                        r.ts,
                        "adjustment",
                        t,
                        sign * money(r.txn_value),
                        mode(op, None, None, None),
                        "statement",
                        ref,
                    )
                )
            elif t in ("Sales Transaction", "Recovered Sales Transaction"):
                product = r.product.replace(" ", "")
                kind = (
                    "reload"
                    if "E-Cash" in product or "Cash" in product
                    else "bart hvd"
                    if "HVD" in product
                    else "pass"
                )
                purchases.append(
                    Purchase(
                        account,
                        owner,
                        r.ts,
                        kind,
                        r.product,
                        money(r.txn_value),
                        _pass_category(r.product, op),
                        "statement",
                        ref,
                    )
                )
    return boardings, purchases


def _pass_category(product: str, op: str) -> str:
    text = f"{product} {op}"
    if "Caltrain" in text:
        return "Caltrain"
    if "BART" in text:
        return "BART"
    return MUNI_BUS if "Muni" in text or "Fastpass" in text else op


def from_csv(
    rows: Iterable[CsvRow], owners: dict[str, str], *, source: str = "csv"
) -> list[Boarding]:
    """Boardings from the ride CSV, or (source "bankcard") a bank card's."""
    out = []
    for r in rows:
        op = operator(r.operator)
        fare = (r.fare or 0.0) * (
            HVD_RATE if "BART Value" in (r.pass_type or "") else 1
        )
        route = (
            csv_muni_route(r.start_location)
            if op == "Muni"
            else csv_bus_route(op, r.start_location)
        )
        out.append(
            Boarding(
                r.account_number,
                owners.get(r.account_number, r.account_number),
                r.start,
                op,
                mode(op, route, r.start_location, r.fare),
                r.start_location,
                route,
                fare,
                source,
                f"{source}:{r.trip_id}",
                end_location=r.end_location,
            )
        )
    return out


def _monthly_operator(r: MonthlyRow) -> str:
    loc = r.location
    if loc.startswith("SFM") or "(Muni)" in loc or loc in SUBWAY_STATIONS:
        return "Muni"
    if "ACT" in loc:
        return "AC Transit"
    if "SAM" in loc:
        return "SamTrans"
    if "GGF" in loc:
        return GG_FERRY
    if loc == "Treasure Island":
        return TI_FERRY
    if "Ferry" in loc or r.route.upper() == "FERRY":
        return SF_BAY_FERRY
    if "GGT" in loc:
        return "Golden Gate Transit"
    if loc in CALTRAIN_STATIONS or "(Caltrain)" in loc:
        return "Caltrain"
    if r.txn_type.startswith("Dual") or "(BART)" in loc:
        return "BART"
    return "Other"


_RELOADS = (
    "Remote create of new pass",
    "Periodic auto-load at a TransLink Device",
    "Remote re-load of existing purse",
    "Add value at TOT or TVM",
    "Threshold auto-load at a TransLink Device",
)


def from_monthly(
    rows: Iterable[MonthlyRow], owners: dict[str, str]
) -> tuple[list[Boarding], list[Purchase]]:
    """Rides and purchases from the old app's parsed monthly statements."""
    boardings: list[Boarding] = []
    purchases: list[Purchase] = []
    by_account: dict[str, list[MonthlyRow]] = defaultdict(list)
    for r in rows:
        if r.txn_type != "Manual entry":
            by_account[r.account_number].append(r)

    for account, acct_rows in by_account.items():
        owner = owners.get(account, account)
        open_entry: Boarding | None = None
        for r in sorted(acct_rows, key=lambda x: (x.ts, x.id)):
            t = r.txn_type
            rate = _rate(r.product)
            ref = f"monthly:{r.id}"
            op = _monthly_operator(r)
            if t.startswith(("Single-tag", "Dual-tag entry")):
                fare = money(r.debit) * rate
                b = Boarding(
                    account,
                    owner,
                    r.ts,
                    op,
                    mode(op, r.route, r.location, fare),
                    r.location or None,
                    r.route or None,
                    fare,
                    "monthly",
                    ref,
                )
                boardings.append(b)
                if t.startswith("Dual-tag entry"):
                    open_entry = b
            elif t.startswith("Dual-tag exit") and open_entry is not None:
                open_entry.fare += (money(r.debit) - money(r.credit)) * rate
                open_entry.end_location = r.location or None
                if op == TI_FERRY and open_entry.operator in FERRIES:
                    # The island's ferry leaves from SF Bay Ferry's slips at
                    # the Ferry Building: its exit says which boat it was.
                    open_entry.operator = open_entry.mode = TI_FERRY
                open_entry = None
            elif t in _RELOADS:
                product = r.product
                kind = (
                    "pass"
                    if "Pass" in product or "Fastpass" in product
                    else "bart hvd"
                    if "HVD" in product
                    else "reload"
                )
                purchases.append(
                    Purchase(
                        account,
                        owner,
                        r.ts,
                        kind,
                        product,
                        money(r.credit),
                        _pass_category(product, op),
                        "monthly",
                        ref,
                    )
                )
    return boardings, purchases


def manual_boardings(
    manual: Iterable[ManualRow],
    monthly: Iterable[MonthlyRow],
    tapped: Sequence[Boarding],
    owners: dict[str, str],
) -> list[Boarding]:
    """Hand-entered rides that no tapped ride already accounts for."""
    # (owner, day, mode) -> [(account, operator, ref), ...] per list
    lists: list[dict[tuple[str, date, str], list[tuple[str, str, str]]]] = [
        defaultdict(list),
        defaultdict(list),
    ]
    rides = set(OPERATORS.values())
    for r in manual:
        op, md = manual_mode(r.operator)
        if op not in rides:
            continue
        owner = owners.get(r.account_number, r.account_number)
        lists[0][(owner, r.day, md)].append((r.account_number, op, f"manual:{r.id}"))
    for r in monthly:
        if r.txn_type != "Manual entry":
            continue
        op, md = manual_mode(r.manual_category)
        if op not in rides:
            continue  # e.g. a hand-noted reload
        owner = owners.get(r.account_number, r.account_number)
        lists[1][(owner, r.ts.date(), md)].append(
            (r.account_number, op, f"monthly:{r.id}")
        )

    tapped_count = Counter((b.owner, b.ts.date(), b.operator) for b in tapped)
    out = []
    for key in sorted(set(lists[0]) | set(lists[1])):
        a, b = lists[0].get(key, []), lists[1].get(key, [])
        day_rides = a if len(a) >= len(b) else b
        owner, day, md = key
        op = day_rides[0][1]
        skip = 0
        if op in _TAPPED_MANUAL:
            skip = min(tapped_count[(owner, day, op)], len(day_rides))
            tapped_count[(owner, day, op)] -= skip
        for account, op_, ref in day_rides[skip:]:
            out.append(
                Boarding(
                    account,
                    owner,
                    datetime.combine(day, datetime.min.time()),
                    op_,
                    md,
                    None,
                    None,
                    0.0,
                    "manual",
                    ref,
                )
            )
    return out


# A pass bought on or after this day of a month may be for the next month
# (Clipper sells next month's pass in the second half of the month).
_NEXT_MONTH_SALE_DAY = 10


def _next_month(day: date) -> date:
    return (day.replace(day=1) + timedelta(days=32)).replace(day=1)


def _pass_system(product: str) -> str:
    """The category a pass's spend goes under, from its name alone."""
    if "Muni" in product or "Fast Pass" in product or "Fastpass" in product:
        return MUNI_BUS
    named = {name for name in OPERATORS if product.startswith(name)}
    return OPERATORS[max(named, key=len)] if named else "Other"


_NOT_DONE = ("fail", "cancel", "declin", "reject", "error", "void")
# One sale can be listed as the order and again as its load onto the card.
_SAME_SALE = timedelta(days=3)


def from_orders(rows: Iterable[OrderRow], owners: dict[str, str]) -> list[Purchase]:
    """Passes, reloads and refunds from Clipper's order history.

    A refund is kept apart from spend: Clipper may also have corrected the
    ride's fare, and taking it off twice would be wrong.
    """
    out: list[Purchase] = []
    passes: dict[tuple[str, str], datetime] = {}

    def add(r: OrderRow, kind: str, product: str, amount: float, category: str) -> None:
        owner = owners.get(r.account_number, r.account_number)
        ref = f"order:{r.id}" if kind != "pass" else f"order:{r.id}:{product}"
        out.append(
            Purchase(
                r.account_number,
                owner,
                r.ts,
                kind,
                product,
                amount,
                category,
                "order",
                ref,
            )
        )

    for r in sorted(rows, key=lambda r: (r.ts, r.id)):
        kind, status = r.order_type.casefold(), r.status.casefold()
        if not is_sale(kind) or any(word in status for word in _NOT_DONE):
            continue
        if "refund" in kind:
            if r.amount:
                add(r, "refund", r.order_type, -abs(r.amount), "Other")
            continue
        products = ordered_products(r.products)
        bought = [p for p in products if is_pass(p)]
        for product in bought:
            last = passes.get((r.account_number, product))
            if last is not None and r.ts - last <= _SAME_SALE:
                continue
            # The amount is the whole order's.
            price = (
                r.amount if len(products) == 1 else pass_price(product, r.ts.date())
            ) or pass_price(product, r.ts.date())
            if price:
                passes[(r.account_number, product)] = r.ts
                add(r, "pass", product, price, _pass_system(product))
        if products and all(is_cash(p) for p in products) and r.amount:
            add(r, "reload", "; ".join(products), r.amount, "Other")
    return out


def _name_lines(boardings: Iterable[Boarding]) -> None:
    """Put each ride under its line's own code (see ``modes.line_code``)."""
    for b in boardings:
        op, route = line_code(b.operator, b.route)
        if (op, route) == (b.operator, b.route):
            continue
        if b.location == b.route:  # the ride CSV gives a bus's line as its stop
            b.location = route
        if b.mode == b.operator:
            b.mode = op
        b.operator, b.route = op, route


def inferred_passes(
    rows: Iterable[CsvRow], bought: Sequence[Purchase], owners: dict[str, str]
) -> list[Purchase]:
    """One pass purchase per card, month and system ridden but never seen bought.

    Each pass bought covers one month: the month it was bought
    in, or the next if bought from the 10th on. Months are matched in order,
    the card's own purchases first, then any of the owner's (a replaced card,
    or a monthly-statement row filed under another card). A month left over
    gets a pass at its published price, if known.
    """
    first: dict[tuple[str, date, str], CsvRow] = {}
    for r in sorted(rows, key=lambda r: r.start):
        if (
            r.pass_type
            and (r.fare or 0) == 0
            and pass_price(r.pass_type, r.start.date())
            and pass_days(r.pass_type) is None
        ):
            month = r.start.date().replace(day=1)
            first.setdefault((r.account_number, month, _pass_system(r.pass_type)), r)

    unused: dict[tuple[str, str], list[Purchase]] = defaultdict(list)
    for p in sorted(bought, key=lambda p: p.ts):
        if p.kind == "pass":
            unused[(p.owner, p.category)].append(p)

    def covers(p: Purchase, month: date) -> bool:
        bought_in = p.ts.date().replace(day=1)
        return month == bought_in or (
            p.ts.day >= _NEXT_MONTH_SALE_DAY and month == _next_month(bought_in)
        )

    out = []
    for (account, month, category), r in sorted(first.items(), key=lambda kv: kv[0][1]):
        owner = owners.get(account, account)
        pool = unused[(owner, category)]
        match = next(
            (p for p in pool if p.account_number == account and covers(p, month)),
            None,
        ) or next((p for p in pool if covers(p, month)), None)
        if match is not None:
            pool.remove(match)
            continue
        product = r.pass_type or ""
        price = pass_price(product, month)
        if price is None:
            continue
        out.append(
            Purchase(
                account,
                owner,
                r.start,
                "pass",
                product,
                price,
                category,
                "csv",
                f"csv-pass:{account}:{month:%Y-%m}:{category}",
            )
        )
    return out


# A pass can be bought this long before the first ride on it.
_BOUGHT_AHEAD = timedelta(days=60)


def inferred_day_passes(
    rows: Iterable[CsvRow], bought: Sequence[Purchase], owners: dict[str, str]
) -> list[Purchase]:
    """One purchase per run of days a 31-day pass must have covered.

    The first ride on one starts it; the next ride after it has run out starts
    another. One that matches a pass we saw bought isn't added again.
    """
    unused = [p for p in bought if p.kind == "pass"]
    ends: dict[tuple[str, str], date] = {}  # each card's pass: its last day
    out = []
    for r in sorted(rows, key=lambda r: r.start):
        product = r.pass_type or ""
        days = pass_days(product)
        day = r.start.date()
        key = (r.account_number, product)
        if not days or r.fare or day <= ends.get(key, date.min):
            continue
        ends[key] = day + timedelta(days=days - 1)
        category = _pass_system(product)
        match = next(
            (
                p
                for p in unused
                if p.account_number == r.account_number
                and p.category == category
                and p.ts.date() <= day <= (p.ts + _BOUGHT_AHEAD).date()
            ),
            None,
        )
        if match is not None:
            unused.remove(match)
            continue
        price = pass_price(product, day)
        if price is not None:
            out.append(
                Purchase(
                    r.account_number,
                    owners.get(r.account_number, r.account_number),
                    r.start,
                    "pass",
                    product,
                    price,
                    category,
                    "csv",
                    f"csv-pass:{r.account_number}:{day}:{category}",
                )
            )
    return out


def bike_place(text: str | None) -> str | None:
    """A receipt's place, tidied: the dock, or the street line of an address."""
    if not text:
        return text
    text = text.removeprefix("VIRTUAL STATION:").strip()
    if text.endswith(", United States"):
        return text.split(",", 1)[0].strip()
    return text


def _bike_boarding(
    user_id: str,
    ts: datetime,
    fare: float,
    ref: str,
    location: str | None,
    end_location: str | None,
    stations: tuple[str | None, str | None] = (None, None),
    estimated: bool = False,
) -> Boarding:
    return Boarding(
        bike_account(user_id),
        user_id,
        ts,
        LYFT_BIKE,
        LYFT_BIKE,
        bike_place(location),
        None,
        fare,
        "lyft",
        ref,
        end_location=bike_place(end_location),
        station_id=stations[0],
        end_station_id=stations[1],
        fare_estimated=estimated,
    )


def _pair_receipts(
    trips: Sequence[BikeTrip], by_user: Mapping[str, Sequence[BikeRide]]
) -> dict[int, BikeRide]:
    """Index in trips -> its receipt, at most one each.

    A bike that wouldn't unlock leaves a ride of a minute or none right before
    the real one, so a ride as long as the receipt says beats a closer one that
    isn't. Friends' receipts go last, so none takes the rider's own ride.
    """
    candidates = []
    for i, t in enumerate(trips):
        times = [t.start] + ([t.reserved] if t.reserved else [])
        minutes = minutes_billed(t.start, t.end)
        for r in by_user.get(t.user_id, ()):
            gap = min(abs(r.start - at) for at in times)
            if gap <= MATCH_WINDOW:
                off = r.minutes is not None and abs(r.minutes - minutes) > 1
                rank = (r.guest_ref is not None, off, gap, i, r.receipt)
                candidates.append((rank, i, r))
    paired: dict[int, BikeRide] = {}
    used: set[tuple[str, str]] = set()
    for _rank, i, r in sorted(candidates, key=lambda c: c[0]):
        if i not in paired and (r.user_id, r.receipt) not in used:
            paired[i] = r
            used.add((r.user_id, r.receipt))
    return paired


def _bike_rate(
    day: datetime, receipts: Iterable[BikeRide], member_since: date | None
) -> BikeRate:
    """What a minute cost the rider then, going by their receipts near it.

    ``member_since`` is what they told us in Settings: receipts from the other
    side of that day say nothing about this one. With neither, a member.
    """

    def member(at: datetime) -> bool:
        return member_since is None or at.date() >= member_since

    near = min(
        (
            r
            for r in receipts
            if r.rate is not None
            and abs(r.start - day) <= RATE_WINDOW
            and member(r.start) == member(day)
        ),
        key=lambda r: abs(r.start - day),
        default=None,
    )
    if near is None or near.rate is None:
        return published_rate(day.date(), member(day))
    was_member = near.rate.unlock == 0
    published = published_rate(day.date(), was_member)
    same_prices = published_rate(near.start.date(), was_member) == published
    return near.rate if same_prices else published


def from_bikes(
    trips: Iterable[BikeTrip],
    rides: Iterable[BikeRide],
    memberships: Iterable[BikeMembership],
    member_since: Mapping[str, date],
) -> tuple[list[Boarding], list[Purchase]]:
    """Lyft Bike rides, each priced by its receipt or else an estimate, and the
    charges that aren't rides (memberships, friends' fares)."""
    receipts: dict[tuple[str, str], BikeRide] = {}
    for r in rides:
        receipts.setdefault((r.user_id, r.receipt), r)
    by_user: dict[str, list[BikeRide]] = defaultdict(list)
    for r in sorted(receipts.values(), key=lambda x: (x.start, x.receipt)):
        by_user[r.user_id].append(r)

    trip_list = sorted(trips, key=lambda x: (x.user_id, x.start, x.id))
    paired = _pair_receipts(trip_list, by_user)
    used = {(r.user_id, r.receipt) for r in paired.values()}

    boardings: list[Boarding] = []
    for i, t in enumerate(trip_list):
        match = paired.get(i)
        if match is not None and match.guest_ref:
            continue
        if match is not None:
            fare = match.cost
        else:
            rate = _bike_rate(
                t.start, by_user.get(t.user_id, ()), member_since.get(t.user_id)
            )
            fare = estimate(t.start, t.end, rate, t.reserved)
        boardings.append(
            _bike_boarding(
                t.user_id,
                t.start,
                fare,
                f"lyft-ride:{t.id}",
                (match.start_location if match else None) or t.start_name,
                (match.end_location if match else None) or t.end_name,
                (t.start_station, t.end_station),
                estimated=match is None,
            )
        )
    guests: list[BikeMembership] = []
    for r in (r for user_rides in by_user.values() for r in user_rides):
        if r.guest_ref:
            guests.append(
                BikeMembership(
                    r.user_id,
                    r.guest_ref,
                    r.start,
                    BIKE_GUEST_RIDE,
                    r.cost,
                    "adjustment",
                )
            )
        elif (r.user_id, r.receipt) not in used:
            boardings.append(
                _bike_boarding(
                    r.user_id,
                    r.start,
                    r.cost,
                    f"lyft:{r.receipt}",
                    r.start_location,
                    r.end_location,
                )
            )
    purchases = [
        Purchase(
            bike_account(m.user_id),
            m.user_id,
            m.ts,
            m.kind,
            m.product,
            m.amount,
            LYFT_BIKE,
            "lyft",
            m.ref,
        )
        for m in [*memberships, *guests]
    ]
    return boardings, purchases


def add_journeys(boardings: list[Boarding]) -> None:
    """Number journeys: tapped boardings within 120 min of the chain's first one.

    Every boarding after a chain's first is marked a transfer.

    Chains run per card, so hiding one card never takes away a journey that
    began on another. A hand-entered ride has only a date, so it is always its
    own journey and never breaks up a chain of taps. So is a bike ride: there
    are no transfers between bikes.

    The number comes from the chain's first ride, not from its place in the
    list, so a new ride leaves every other journey's number as it was (and the
    rebuild doesn't have to write those rows again).
    """
    alone = ("manual", "lyft")
    boardings.sort(key=lambda b: (b.account_number, b.ts, b.source_ref))
    used: set[int] = set()

    def number(first: Boarding) -> int:
        key = f"{first.account_number}|{first.ts.isoformat()}|{first.source_ref}"
        # 48 bits: exact in JavaScript too.
        n = int.from_bytes(blake2b(key.encode(), digest_size=6).digest())
        while n in used:
            n += 1
        used.add(n)
        return n

    n = 0
    card = None
    start: datetime | None = None
    ridden: set[str] = set()  # operators so far in this chain
    for b in boardings:
        if b.source in alone:
            b.journey = number(b)
            continue
        if b.account_number != card or start is None or b.ts - start > JOURNEY_WINDOW:
            n = number(b)
            start = b.ts
            ridden = set()
        card = b.account_number
        b.journey = n
        b.transfer = bool(ridden)
        b.operator_seen = b.operator in ridden
        ridden.add(b.operator)


def build(
    *,
    csv_rows: Sequence[CsvRow],
    statement_rows: Sequence[StatementRow],
    monthly_rows: Sequence[MonthlyRow],
    manual_rows: Sequence[ManualRow],
    owners: dict[str, str],
    bank_rows: Sequence[CsvRow] = (),
    bike_trips: Sequence[BikeTrip] = (),
    bike_rides: Sequence[BikeRide] = (),
    bike_memberships: Sequence[BikeMembership] = (),
    bike_member_since: Mapping[str, date] | None = None,
    order_rows: Sequence[OrderRow] = (),
) -> Built:
    """Every rider's rides, purchases and monthly totals from all the raw rows.

    Where sources overlap, the module docstring says which one wins.
    """
    stmt_b, stmt_p = from_statements(statement_rows, owners)
    kept: list[Boarding] = list(stmt_b)

    # 2. CSV rows the same card's statement doesn't already have.
    csv_b = from_csv(csv_rows, owners)
    by_card: dict[str, list[datetime]] = defaultdict(list)
    for b in stmt_b:
        by_card[b.account_number].append(b.ts)
    csv_groups: dict[str, list[Boarding]] = defaultdict(list)
    for b in csv_b:
        csv_groups[b.account_number].append(b)
    for account, group in csv_groups.items():
        dup = _match(by_card[account], [b.ts for b in group], MATCH_WINDOW)
        kept.extend(b for i, b in enumerate(group) if i not in dup)
    kept.extend(from_csv(bank_rows, owners, source="bankcard"))

    # 3. Monthly rows none of the owner's cards already have. They are matched
    # against every statement row and CSV tap, exits included: the old parse
    # sometimes filed an exit as an entry.
    mon_b, mon_p = from_monthly(monthly_rows, owners)
    by_owner: dict[str, list[datetime]] = defaultdict(list)
    for r in statement_rows:
        if r.txn_type in ("Single Journey", "Entry Tag") or "Exit Tag" in r.txn_type:
            by_owner[owners.get(r.account_number, r.account_number)].append(r.ts)
    for b in kept:
        if b.source in ("csv", "bankcard"):
            by_owner[b.owner].append(b.ts)
    for r in (*csv_rows, *bank_rows):
        if r.end is not None:
            by_owner[owners.get(r.account_number, r.account_number)].append(r.end)
    mon_groups: dict[str, list[Boarding]] = defaultdict(list)
    for b in mon_b:
        mon_groups[b.owner].append(b)
    for owner, group in mon_groups.items():
        dup = _match(by_owner[owner], [b.ts for b in group], MATCH_WINDOW)
        kept.extend(b for i, b in enumerate(group) if i not in dup)

    purchases = list(stmt_p)
    p_owner: dict[str, list[datetime]] = defaultdict(list)
    for p in stmt_p:
        p_owner[p.owner].append(p.ts)
    mp_groups: dict[str, list[Purchase]] = defaultdict(list)
    for p in mon_p:
        mp_groups[p.owner].append(p)
    for owner, group in mp_groups.items():
        dup = _match(p_owner[owner], [p.ts for p in group], MATCH_WINDOW)
        purchases.extend(p for i, p in enumerate(group) if i not in dup)

    purchases.extend(from_orders(order_rows, owners))
    inferred = inferred_passes(csv_rows, purchases, owners)
    inferred += inferred_day_passes(csv_rows, purchases, owners)
    purchases.extend(inferred)

    # 4. Hand-entered rides.
    kept.extend(manual_boardings(manual_rows, monthly_rows, kept, owners))

    # 5. Lyft Bike rides and memberships.
    bike_b, bike_p = from_bikes(
        bike_trips, bike_rides, bike_memberships, bike_member_since or {}
    )
    kept.extend(bike_b)
    purchases.extend(bike_p)

    _name_lines(kept)
    add_journeys(kept)
    return Built(kept, purchases, monthly_totals(kept, purchases))


def monthly_totals(
    boardings: Sequence[Boarding], purchases: Sequence[Purchase]
) -> dict[tuple[str, str, str], MonthTotal]:
    """(account, 'YYYY-MM', category) -> counts and spend.

    A journey counts in the month and category of its first boarding. A pass
    counts in the month it was bought, under its operator's mode with the
    most boardings that month (a Muni pass mostly rides buses or Metro).
    """
    totals: dict[tuple[str, str, str], MonthTotal] = defaultdict(MonthTotal)
    seen_journeys = set()
    mode_counts: Counter[tuple[str, str, str]] = Counter()
    for b in boardings:
        period = b.ts.strftime("%Y-%m")
        t = totals[(b.account_number, period, b.mode)]
        t.boardings += 1
        t.fares += b.fare
        if b.journey not in seen_journeys:
            seen_journeys.add(b.journey)
            t.journeys += 1
        mode_counts[(b.owner, period, b.mode)] += 1

    for p in purchases:
        if p.kind not in ("pass", "adjustment"):
            continue  # reloads fund fares already counted
        period = p.ts.strftime("%Y-%m")
        category = p.category
        if p.kind == "pass" and category == MUNI_BUS:
            muni = {
                m: n
                for (o, per, m), n in mode_counts.items()
                if o == p.owner and per == period and m.startswith(("Muni", "Cable"))
            }
            if muni:
                category = max(sorted(muni), key=lambda m: muni[m])
        t = totals[(p.account_number, period, category)]
        if p.kind == "pass":
            t.passes += p.amount
        else:
            t.adjustments += p.amount
    return dict(totals)
