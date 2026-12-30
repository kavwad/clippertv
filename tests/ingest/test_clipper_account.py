"""What a Clipper account shows besides rides: cards, their types, orders."""

from unittest.mock import MagicMock

import libsql
import pytest

from clippertv.data.db import Database
from clippertv.data.migrate import migrate
from clippertv.ingest.clipper import (
    AccountCard,
    ClipperSession,
    ClipperUnavailable,
    fetch_card_type,
    parse_cards,
    parse_orders,
)
from clippertv.ingest.pipeline import store_orders

HEADER = (
    '"ACCOUNT NUMBER","AMOUNT","DATE","ORDER #","ORDER STATUS","ORDER TYPE",'
    '"PAYMENT","PAYMENT #","PRODUCTS"\n'
)


def order_row(
    amount="$96.00",
    status="Fulfilled",
    kind="Sale",
    products="Caltrain Adult 1 Zone Monthly Pass; ",
):
    return (
        f'"100000000002","{amount}","01/28/2026 08:15:00","A1","{status}",'
        f'"{kind}","Visa 9999","pay-ref-77","{products}"\n'
    )


def _card(account: str, name: str) -> str:
    return (
        f'<div id="card-{account}"><span class="nickname-txt">{name}</span>'
        "<span>(1234)</span></div>"
    )


def _page(cards: str) -> str:
    return f'<input name="_csrf" value="t"><div id="all-cards">{cards}</div>'


def test_cards_and_their_names():
    page = _page(
        _card("100000000002", " Work ")
        + _card("100000000003", "Personal (1234)")
        + _card("100000000004", "")
        + _card("100000000005", "1200000001")
    )
    assert parse_cards(page) == [
        AccountCard("100000000002", "Work"),
        AccountCard("100000000003", "Personal"),
        AccountCard("100000000004"),
        AccountCard("100000000005"),
    ]


def test_no_cards_is_only_said_of_a_page_that_would_list_them():
    assert parse_cards(_page("<p>Add a card</p>")) == []
    assert parse_cards("<h1>Down for maintenance</h1>") is None
    # Cards, but not marked up the way we know.
    assert parse_cards(_page('<div id="card_new_12"></div>')) is None
    assert parse_cards(_page('<b class="nickname-txt">Work</b>')) is None


def _session(status: int, body: str) -> ClipperSession:
    session = ClipperSession()
    session.csrf_token = "t"
    session.post = MagicMock(return_value=MagicMock(status_code=status, text=body))
    return session


def test_card_type():
    body = "<dl><dt>Status</dt><dd>Active</dd><dt>Card Type</dt><dd> Senior </dd></dl>"
    session = _session(200, body)
    assert fetch_card_type(session, "100000000002") == "Senior"
    assert session.post.call_args.kwargs["data"] == {
        "_csrf": "t",
        "transitAccount": "100000000002",
    }
    assert fetch_card_type(_session(200, "<p>?</p>"), "1") is None
    with pytest.raises(ClipperUnavailable):
        fetch_card_type(_session(500, ""), "1")


def test_order_amounts_and_blanks():
    rows = [order_row(a) for a in ("$1,096.50", "N/A", "($3.50)")]
    parsed = parse_orders(HEADER + "".join(rows))
    assert [o.amount for o in parsed] == [1096.5, None, -3.5]
    assert parse_orders("") == []
    assert parse_orders(HEADER + order_row().replace("A1", "N/A")) == []


def test_an_unknown_order_format_is_an_error():
    with pytest.raises(ValueError, match="DATE"):
        parse_orders('"ACCOUNT NUMBER","ORDER #","AMOUNT","PRODUCTS"\n')


def test_moving_a_card_to_clippers_new_system_is_nothing_new_to_check():
    db = Database(lambda: libsql.connect(":memory:"))
    migrate(db.conn)
    moved = order_row(
        kind="Conversion",
        products="LegacyConversionFee; Open Transit Regular; Cash Value; ",
    )
    stored = store_orders(db, parse_orders(HEADER + moved))
    assert (stored.new, stored.first_sightings) == (1, [])


def _sightings(products, card_names=()):
    db = Database(lambda: libsql.connect(":memory:"))
    migrate(db.conn)
    orders = parse_orders(HEADER + order_row(products=products))
    return store_orders(db, orders, card_names).first_sightings


def test_a_new_cards_nickname_is_not_a_product():
    assert _sightings("Cash Value; Work card; ", ["work card", "Old one"]) == []
    assert _sightings("Cash Value; IosWalletEndorVTokenMedia; ") == []
    # Renamed since it was bought: worth a look, but never shown.
    assert _sightings("Cash Value; Work card; ") == ["(unnamed item)"]


def test_a_new_product_beside_cash_or_a_card_is_still_reported():
    sold = "Cash Value; VTA Monthly Pass; Work card; "
    assert _sightings(sold, ["Work card"]) == ["VTA Monthly Pass"]
    assert _sightings("Regional Ticket; ") == ["Regional Ticket"]


def test_orders_are_stored_once_and_corrected_without_payment_details():
    db = Database(lambda: libsql.connect(":memory:"))
    migrate(db.conn)
    first = store_orders(db, parse_orders(HEADER + order_row(status="Pending")))
    assert (first.seen, first.new) == (1, 1)
    assert first.first_sightings == ["Caltrain Adult 1 Zone Monthly Pass"]

    again = store_orders(db, parse_orders(HEADER + order_row()))
    assert (again.seen, again.new, again.first_sightings) == (1, 0, [])
    [row] = db.execute("SELECT * FROM raw_orders").fetchall()
    assert "Fulfilled" in row
    assert not any("9999" in str(v) or "pay-ref" in str(v) for v in row)
