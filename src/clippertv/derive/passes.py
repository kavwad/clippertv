"""Passes the ride CSV shows being used but never shows being bought.

Clipper's ride CSV has no purchase rows. A ride on a pass comes with a $0 fare
and the pass's name in PASS ("Muni-Only Pass (Adult)", "Caltrain Adult 3 Zone
Monthly"), so a rider with only the CSV would show no spend for a month they
paid for a pass. Each such month gets one pass purchase, priced from the
published prices below, unless the rider already has a pass for that system
bought around then (from a statement).

A product not listed here gets nothing: the ingest reports a PASS name it has
never seen, so a new one can be priced and added.
"""

from __future__ import annotations

import re
from collections.abc import Collection
from datetime import date

# (effective_from, price), oldest first. Adult prices from SFMTA's notices;
# $81 / $98 match the passes bought in 2022-23 in our own statements.
_MUNI = {
    "Muni-Only Pass (Adult)": [
        (date(2020, 1, 1), 81.00),
        (date(2025, 1, 1), 85.00),
        (date(2025, 7, 1), 86.00),
    ],
    "Muni Fast Pass (Adult)": [  # the "A" pass: Muni plus BART within SF
        (date(2020, 1, 1), 98.00),
        (date(2025, 1, 1), 102.00),
        (date(2025, 7, 1), 104.00),
    ],
}

# AC Transit's pass is for 31 days in a row, not a calendar month. Prices from
# its fare schedules: $84.60 held until July 2025.
_AC_TRANSIT = {
    "AC Transit 31-day Adult Local": [
        (date(2020, 1, 1), 84.60),
        (date(2025, 7, 1), 90.00),
        (date(2026, 7, 1), 99.00),
    ],
}
_DAYS = {"AC Transit 31-day Adult Local": 31}

# A Caltrain monthly pass costs 24 one-way Clipper fares for its zones (3 zones
# was $184.80 in 2023-24: 24 x $7.70). One-way: base + $2.25 per extra zone,
# the same steps as stations/data/fares.csv.
_CALTRAIN_BASE = [
    (date(2020, 1, 1), 3.20),
    (date(2025, 7, 1), 3.45),
    (date(2026, 1, 1), 4.00),
]
_CALTRAIN_ZONE_STEP = 2.25
_CALTRAIN_RIDES = 24
_CALTRAIN_ADULT = re.compile(r"^Caltrain Adult (\d) Zones? Monthly")


def _as_of(prices: list[tuple[date, float]], day: date) -> float | None:
    price = None
    for start, value in prices:
        if start <= day:
            price = value
    return price


def pass_price(product: str, day: date) -> float | None:
    """What the pass named ``product`` cost on ``day``, if known."""
    if prices := _MUNI.get(product) or _AC_TRANSIT.get(product):
        return _as_of(prices, day)
    m = _CALTRAIN_ADULT.match(product)
    if m:
        base = _as_of(_CALTRAIN_BASE, day)
        if base is None:
            return None
        zones = int(m.group(1))
        return round(_CALTRAIN_RIDES * (base + _CALTRAIN_ZONE_STEP * (zones - 1)), 2)
    return None


def pass_days(product: str) -> int | None:
    """How many days in a row a pass lasts; None for a calendar month's."""
    return _DAYS.get(product)


def ordered_products(text: str) -> list[str]:
    """The products on one order: "Cash Value; X Monthly Pass; " is two."""
    return [p.strip() for p in text.split(";") if p.strip()]


_PASS_WORDS = re.compile(
    r"\b(pass|fastpass|month(ly)?|(\d+|one|seven)[- ]?day)\b", re.I
)


def is_cash(product: str) -> bool:
    """Whether a product is money to ride with, a BART discount purse included."""
    return bool(re.search(r"cash|value|HVD", product, re.I))


def is_pass(product: str) -> bool:
    """Whether a product is a pass, going by its name."""
    return not is_cash(product) and bool(_PASS_WORDS.search(product))


# What Clipper calls a card in a phone's wallet, listed on the order for it.
_CARD_MEDIA = {"ioswalletendorvtokenmedia"}


def unfamiliar(text: str, card_names: Collection[str] = ()) -> str | None:
    """What on an order needs a person's look, or None if nothing does.

    An order for a new card lists the card too, by its nickname. That can hold
    a rider's name, so one that isn't in ``card_names`` (renamed since) is
    reported without its text.
    """
    products = ordered_products(text)
    known = {n.strip().casefold() for n in card_names} | _CARD_MEDIA
    new = [p for p in products if not is_cash(p) and p.casefold() not in known]
    if not new:
        return None
    shown = [p if is_pass(p) or len(products) == 1 else "(unnamed item)" for p in new]
    return "; ".join(shown)


# Orders that move what a card already has, or cost nothing. A pass moved to a
# new card was paid for once.
_NOT_SALES = {"transfer", "conversion", "issue virtual card", "autoloadenrollment"}


def is_sale(order_type: str) -> bool:
    """Whether an order of this type can be something bought (or refunded)."""
    return order_type.casefold() not in _NOT_SALES
