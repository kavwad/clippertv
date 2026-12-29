"""Passes, reloads and refunds from Clipper's order history."""

from datetime import datetime

from clippertv.derive.build import OrderRow, build
from clippertv.derive.passes import is_pass
from tests.derive.test_build import B1, K1, OWNERS, csv_row

CALTRAIN = "Caltrain Adult 1 Zone Monthly Pass"
AC = "AC Transit 31-day Adult Local"


def order(when, products, amount, *, kind="Sale", status="Fulfilled", card=B1, n=1):
    ts = datetime.fromisoformat(when)
    return OrderRow(n, card, ts, kind, products, status, amount)


def _build(orders=(), rides=()):
    return build(
        csv_rows=list(rides),
        statement_rows=[],
        monthly_rows=[],
        manual_rows=[],
        owners=OWNERS,
        order_rows=list(orders),
    )


def _bought(built):
    return [
        (p.kind, p.product, p.amount, p.category, p.source) for p in built.purchases
    ]


def test_a_pass_is_spend_and_a_reload_is_not():
    built = _build(
        [
            order("2026-01-28T08:00:00", f"{CALTRAIN}; ", 96.0),
            order("2026-01-29T08:00:00", "Cash Value; ", 20.0, kind="Autoload", n=2),
        ]
    )
    assert _bought(built) == [
        ("pass", CALTRAIN, 96.0, "Caltrain", "order"),
        ("reload", "Cash Value", 20.0, "Other", "order"),
    ]
    assert built.totals[(B1, "2026-01", "Caltrain")].passes == 96.0
    assert len(built.totals) == 1


def test_a_refund_is_kept_but_not_taken_off_spend():
    kind = "Automated Fare Refund"
    built = _build([order("2026-01-28T08:00:00", "Cash Value; ", 3.5, kind=kind)])
    assert _bought(built) == [("refund", kind, -3.5, "Other", "order")]
    assert built.totals == {}


def test_one_sale_listed_twice_or_moved_to_a_new_card_counts_once():
    built = _build(
        [
            order("2026-01-28T08:00:00", CALTRAIN, 96.0),
            order("2026-01-28T09:00:00", CALTRAIN, 96.0, kind="Service Load", n=2),
            order("2026-02-10T09:00:00", CALTRAIN, 96.0, kind="Transfer", n=3),
            order("2026-02-11T09:00:00", CALTRAIN, 96.0, status="Cancelled", n=4),
            order("2026-02-27T08:00:00", CALTRAIN, 96.0, kind="Autoload", n=5),
        ]
    )
    assert [f"{p.ts:%m-%d}" for p in built.purchases] == ["01-28", "02-27"]


def test_a_pass_bought_with_cash_takes_its_published_price():
    built = _build([order("2026-02-01T08:00:00", f"Cash Value; {CALTRAIN}; ", 116.0)])
    assert _bought(built) == [("pass", CALTRAIN, 96.0, "Caltrain", "order")]
    unsure = _build([order("2026-02-01T08:00:00", "Cash Value; Mystery Pass", 116.0)])
    assert unsure.purchases == []


def test_an_ordered_pass_replaces_the_one_we_would_have_guessed():
    ridden = CALTRAIN.removesuffix(" Pass")
    ride = csv_row(B1, "2026-02-02T08:00:00", "Caltrain", 0.0, pass_type=ridden)
    built = _build([order("2026-01-28T08:00:00", CALTRAIN, 96.0)], [ride])
    assert [p.source for p in built.purchases] == ["order"]


def _ac(when, card=B1):
    return csv_row(card, when, "AC Transit", 0.0, pass_type=AC)


def test_a_31_day_pass_covers_31_days_from_its_first_ride():
    days = ("2023-05-20", "2023-06-01", "2023-06-19", "2023-06-20", "2023-07-20")
    built = _build(rides=[_ac(f"{d}T08:00:00") for d in days])
    assert [(f"{p.ts:%m-%d}", p.amount, p.category) for p in built.purchases] == [
        ("05-20", 84.6, "AC Transit"),
        ("06-20", 84.6, "AC Transit"),
    ]


def test_each_card_has_its_own_31_days_and_a_bought_one_is_not_repeated():
    rides = [_ac("2026-07-10T08:00:00"), _ac("2026-07-11T08:00:00", K1)]
    built = _build([order("2026-07-09T08:00:00", f"{AC}; ", 99.0)], rides)
    assert [(p.account_number, p.source) for p in built.purchases] == [
        (B1, "order"),
        (K1, "csv"),
    ]


def test_what_a_product_is_goes_by_its_name():
    passes = [CALTRAIN, AC, "Muni-Only Pass (Adult)", "SMART 31-Day", "VTA Monthly"]
    assert all(is_pass(p) for p in passes)
    assert not any(is_pass(p) for p in ("Cash Value", "BART HVD 60/64", "Card Fee"))
