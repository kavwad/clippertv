"""Monthly passes ridden in the CSV but never seen bought."""

from datetime import date

from clippertv.derive.build import build
from clippertv.derive.passes import pass_price
from tests.derive.test_build import B1, K1, OWNERS, csv_row, stmt

MUNI_M = "Muni-Only Pass (Adult)"
CALTRAIN_3 = "Caltrain Adult 3 Zone Monthly"


def _build(csv_rows, statement_rows=()):
    return build(
        csv_rows=csv_rows,
        statement_rows=list(statement_rows),
        monthly_rows=[],
        manual_rows=[],
        owners=OWNERS,
    )


def test_prices_follow_the_dates_they_took_effect():
    assert pass_price(MUNI_M, date(2023, 8, 1)) == 81.0
    assert pass_price(MUNI_M, date(2025, 7, 1)) == 86.0
    assert pass_price("Muni Fast Pass (Adult)", date(2025, 1, 1)) == 102.0
    # Matches what our own statements show for 2023-24.
    assert pass_price(CALTRAIN_3, date(2023, 10, 1)) == 184.8
    assert pass_price("Caltrain Adult 1 Zone Monthly", date(2026, 2, 1)) == 96.0
    assert pass_price("Clipper BayPass", date(2026, 2, 1)) is None


def test_a_pass_month_gets_one_purchase_and_shows_as_spend():
    rides = [
        csv_row(B1, f"2025-09-{d:02d}T08:00:00", "Muni", 0.0, pass_type=MUNI_M)
        for d in (2, 3, 4)
    ]
    built = _build(rides)
    [p] = built.purchases
    assert (p.kind, p.amount, p.category) == ("pass", 86.0, "Muni Bus")
    assert built.totals[(B1, "2025-09", "Muni Bus")].passes == 86.0


def test_a_pass_bought_on_a_statement_is_not_counted_again():
    rides = [csv_row(K1, "2023-10-02T09:00:00", "Caltrain", 0.0, pass_type=CALTRAIN_3)]
    bought = stmt(
        K1,
        "2023-09-28T17:15:00",
        "Sales Transaction",
        "Caltrain",
        "184.80",
        product="Caltrain Adult 3 Zone Monthly Pass",
    )
    built = _build(rides, [bought])
    assert [p.source for p in built.purchases] == ["statement"]


def test_unknown_products_and_paid_rides_get_nothing():
    rides = [
        csv_row(B1, "2026-02-02T08:00:00", "BART", 0.0, pass_type="Clipper BayPass"),
        csv_row(B1, "2026-02-02T09:00:00", "Muni", 3.0, pass_type=MUNI_M),
        csv_row(B1, "2026-02-02T10:00:00", "Muni", 0.0, pass_type="Cash Value"),
    ]
    assert _build(rides).purchases == []
