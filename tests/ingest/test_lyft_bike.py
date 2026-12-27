"""Tests for Lyft Bike receipt emails (made-up receipts in the real layouts)."""

from datetime import UTC, datetime
from email.message import EmailMessage

import libsql
import pytest

from clippertv.data.db import Database
from clippertv.data.migrate import migrate
from clippertv.derive.build import BIKE_GUEST_RIDE, BIKE_RESERVATION, bike_account
from clippertv.derive.rebuild import rebuild
from clippertv.ingest.lyft_bike import (
    DownloadError,
    from_message,
    history_minutes,
    html_to_text,
    parse_download_csv,
    parse_history,
    parse_renewal,
    parse_reservation,
    parse_ride,
    store_download,
    store_emails,
    store_history,
    unreadable_emails,
    utc_text,
)

PAD = " \u200c" * 40  # the zero-width padding at the top of every receipt

RIDE_2026 = (
    f"Lyft DECEMBER 3, 2026 AT 6:03 PM Bike ride total: $3.32 Apple Pay (Visa)"
    f" - Details inside{PAD} DECEMBER 3, 2026 AT 6:03 PM Thanks for riding with"
    " us! 111-2222 Free unlock $0.00 Ebike ride ($0.17 per min for 18 min) $3.06"
    " SF Sales Tax $0.26 Apple Pay (Visa) Next billing date: 12/06/2026 $3.32"
    " Member savings Saved this trip $7.35 Your Trip Market St at 10th St"
    " Start 6:03 pm Valencia St at 16th St End 6:20 pm Question about charges?"
    " Receipt # 1000000000000000001 © 2026 Lyft, Inc."
)

RIDE_2021 = (
    "Lyft JULY 3, 2021 AT 7:01 PM Thanks for riding with us! 102-698"
    " Unlock fee $3.00 Ebike ride ($0.20 per min for 16 min) $3.20"
    " SF Sales Tax $0.53 Apple Pay (Visa) $6.73 Your Trip 22nd St Caltrain"
    " Station Start 7:01 pm Harrison St at 20th St End 7:18 pm"
    " Question about charges? Receipt # 1000000000000000002"
)

RIDE_WITH_EXTRAS = (
    "DECEMBER 8, 2026 AT 11:55 PM Thanks for riding with us! 333-4444"
    " Reservation ($0.17 per min for 4 min) $0.68 Free unlock $0.00"
    " Ebike ride ($0.17 per min, up to $2.00) $2.00"
    " Parking fee (out of station) $2.00 SF Sales Tax $0.40 Lyft Pass -$5.08"
    " MasterCard *0000 $0.00 Member savings Saved this trip $5.30 Your Trip"
    " Page St at Masonic Ave Start 11:55 pm 100 Main St, San Francisco, CA"
    " 94105, United States End 12:09 am Question about charges?"
    " Receipt # 1000000000000000003"
)

RENEWAL = (
    "Lyft Receipt inside. IT'S OFFICIAL You've renewed your membership Thanks"
    " for purchasing a Bay Wheels membership. It's valid through January 18,"
    " 2027. Happy riding! Cardholder name: Pat Rider Subscription Type: Bay"
    " Wheels Membership Subtotal $150 Taxes $12.75 TOTAL $162.75 Charged to"
    " Visa *0000"
)


def _group(rider: str, bike: str, receipt: str, fare: str) -> str:
    """One rider's receipt from a group ride; the payer gets one per rider."""
    return (
        f"Lyft DECEMBER 5, 2026 AT 2:10 PM Bike ride total: {fare}{PAD}"
        " DECEMBER 5, 2026 AT 2:10 PM Thanks for taking a Group ride with us!"
        f" {bike} {rider}'s fare breakdown Free unlock $0.00"
        " Ebike ride ($0.17 per min for 12 min) $2.04 SF Sales Tax $0.17"
        f" Visa *0000 {fare} {rider}'s Trip Duboce Park Start 2:10 pm"
        " Ferry Building End 2:22 pm Question about charges?"
        f" Receipt # {receipt}"
    )


GROUP_PAT = _group("Pat", "555-0001", "2000000000000000001", "$2.21")
GROUP_SAM = _group("Sam", "555-0002", "2000000000000000002", "$2.21")

RESERVATION_CANCELLED = (
    f"Lyft DECEMBER 6, 2026 AT 9:00 AM Bike ride total: $0.55 Visa *0000{PAD}"
    " DECEMBER 6, 2026 AT 9:00 AM Your reservation was cancelled 555-0003"
    " Reservation ($0.17 per min for 3 min) $0.51 SF Sales Tax $0.04"
    " Visa *0000 $0.55 Member savings Saved this trip $1.05"
    " 100 Main St, San Francisco, CA 94105, United States"
    " Question about charges? Receipt # 3000000000000000001"
)

NEW_LOGIN = (
    "New Login We noticed a new login to your account from an iPhone near"
    " San Francisco, CA. If this was you, there's nothing to do."
)

WEEKLY = (
    "Your receipt for rides from December 6 to December 12 Lyft WEEKLY RECEIPT"
    " Your bill for Dec 6 - Dec 12 December 7, 2026 12:31 PM $3.69"
    " Bike/scooter fare MasterCard *0000 $3.69"
)


def test_parses_a_current_ride_receipt():
    ride = parse_ride(RIDE_2026)
    assert ride is not None
    assert ride.receipt == "1000000000000000001"
    assert ride.start == datetime(2026, 12, 3, 18, 3)
    assert ride.end == datetime(2026, 12, 3, 18, 20)
    assert ride.bike == "111-2222"
    assert ride.bike_type == "Ebike"
    assert ride.minutes == 18
    assert ride.start_location == "Market St at 10th St"
    assert ride.end_location == "Valencia St at 16th St"
    assert ride.cost == 3.32
    assert ride.credits == 0.0
    assert ride.total == 3.32
    assert ride.saved == 7.35


def test_parses_an_old_receipt_with_an_unlock_fee_and_no_savings():
    ride = parse_ride(RIDE_2021)
    assert ride is not None
    assert ride.charges[0] == ("Unlock fee", 3.00)
    assert ride.cost == ride.total == 6.73
    assert ride.saved is None
    assert ride.start_location == "22nd St Caltrain Station"


def test_reservation_parking_cap_and_credits_past_midnight():
    ride = parse_ride(RIDE_WITH_EXTRAS)
    assert ride is not None
    labels = [label for label, _ in ride.charges]
    assert labels[0].startswith("Reservation")
    assert "Parking fee (out of station)" in labels
    assert ride.cost == 5.08  # what the ride cost before the Lyft Pass paid it
    assert ride.credits == 5.08
    assert ride.total == 0.0
    assert ride.end == datetime(2026, 12, 9, 0, 9)
    assert ride.minutes == 14  # capped rides print no minutes
    assert ride.end_location == "100 Main St, San Francisco, CA 94105, United States"


def test_other_lyft_emails_are_not_rides():
    assert parse_ride(RENEWAL) is None
    assert parse_ride(WEEKLY) is None


def test_parses_a_membership_renewal_in_local_time():
    sent = datetime(2026, 1, 18, 17, 8, tzinfo=UTC)
    renewal = parse_renewal(RENEWAL, sent)
    assert renewal is not None
    assert renewal.ts == datetime(2026, 1, 18, 9, 8)
    assert renewal.total == 162.75
    assert renewal.product == "Bay Wheels Membership"
    assert parse_renewal(RIDE_2026, sent) is None


def _message(body: str, sender: str, msg_id: str) -> EmailMessage:
    msg = EmailMessage()
    msg["From"] = sender
    msg["To"] = "rider@example.com"
    msg["Subject"] = "Ride Receipt"
    msg["Date"] = "Fri, 04 Dec 2026 02:30:34 +0000"
    msg["Message-ID"] = msg_id
    msg.set_content("plain part")
    msg.add_alternative(f"<html><body><p>{body}</p></body></html>", subtype="html")
    return msg


def test_reads_the_html_part_of_a_lyft_bike_email():
    sender = "Lyft Bike Receipts <no-reply@updates.lyftbikes.com>"
    msg = _message(RIDE_2026, sender, "<a@x>")
    found = from_message(msg)
    assert found is not None
    assert found.received_at == datetime(2026, 12, 4, 2, 30, 34, tzinfo=UTC)
    assert parse_ride(found.body) == parse_ride(RIDE_2026)


def test_ignores_mail_from_anyone_else():
    msg = _message(RIDE_2026, "Someone <no-reply@lyftbikes.com.example>", "<b@x>")
    assert from_message(msg) is None


def test_html_to_text_drops_markup_and_padding():
    assert html_to_text("<td>Start</td>\u200c<td>6:03 pm</td>") == "Start 6:03 pm"


@pytest.fixture
def db():
    conn = libsql.connect(":memory:")
    migrate(conn)
    database = Database(lambda: conn)
    database.execute("INSERT INTO users (id, email) VALUES ('u1', 'rider@example.com')")
    database.commit()
    return database


def test_store_and_rebuild_counts_each_receipt_once(db):
    sender = "Bay Wheels Receipts <no-reply@updates.baywheels.com>"
    emails = [
        from_message(_message(RIDE_2026, sender, "<r1@x>")),
        # The same receipt forwarded a second time arrives with a new id.
        from_message(_message(RIDE_2026, sender, "<r1-again@x>")),
        from_message(_message(RIDE_WITH_EXTRAS, sender, "<r2@x>")),
        from_message(_message(RENEWAL, sender, "<m1@x>")),
        from_message(_message(WEEKLY, sender, "<w1@x>")),
    ]
    assert store_emails(db, "u1", [e for e in emails if e]) == 5
    assert store_emails(db, "u1", [e for e in emails if e]) == 0

    built = rebuild(db)
    bikes = [b for b in built.boardings if b.source == "lyft"]
    assert len(bikes) == 2
    assert {b.account_number for b in bikes} == {bike_account("u1")}
    assert [p.amount for p in built.purchases if p.source == "lyft"] == [162.75]

    rows = db.execute(
        "SELECT period, boardings, fares, passes FROM monthly_totals"
        " WHERE account_number = ? AND category = 'Lyft Bike' ORDER BY period",
        [bike_account("u1")],
    ).fetchall()
    # Every test email is dated Dec 4, so the renewal counts in December.
    assert [tuple(r) for r in rows] == [("2026-12", 2, 8.4, 162.75)]


# --- The data download (made-up rows in lyft_bike_scooters.csv's layout) ---

HAIGHT = "baywheels:fbf5768b-ac38-4841-9d94-e56a907dc5d6"  # Haight St at Lyon St
MARKET_10TH = "baywheels:a9c46d92-b21e-489a-b922-3deb4ec1ab35"

DOWNLOAD = (
    "\ufeffreserved_at,cancelled_at,dropped_off_at,unlocked_at,start_lat,start_lng,"
    "destination_lat,destination_lng,distance_travelled_meters\n"
    # Matches RIDE_2026 (6:03 PM Pacific): Market & 10th to a dockless end.
    ",,2026-12-04 02:20:40 UTC,2026-12-04 02:03:41 UTC,37.776619,-122.417385,"
    "37.700000,-122.500000,\n"
    # A short ride a minute before it, with no receipt.
    ",,2026-12-04 02:02:50 UTC,2026-12-04 02:02:05 UTC,37.770519,-122.442326,"
    "37.770519,-122.442326,\n"
    # Reserved at 11:55 PM: RIDE_WITH_EXTRAS's receipt shows the reservation.
    "2026-12-09 07:55:20 UTC,,2026-12-09 08:09:30 UTC,2026-12-09 07:59:40 UTC,"
    "37.770519,-122.442326,37.776619,-122.417385,\n"
    # A cancelled reservation: never ridden.
    "2026-12-10 01:00:00 UTC,2026-12-10 01:01:00 UTC,,,,,,,\n"
)


def test_parse_download_keeps_every_column_as_text():
    rows = parse_download_csv(DOWNLOAD)
    assert len(rows) == 4
    assert rows[0]["unlocked_at"] == "2026-12-04 02:03:41 UTC"
    assert rows[0]["reserved_at"] == ""
    assert rows[3]["cancelled_at"] == "2026-12-10 01:01:00 UTC"


def test_parse_download_refuses_another_file():
    with pytest.raises(DownloadError):
        parse_download_csv("created_at,amount,currency\n")


def test_utc_text_is_pacific_time():
    assert utc_text("2026-12-04 02:03:41 UTC") == datetime(2026, 12, 3, 18, 3, 41)
    assert utc_text("") is None


def test_download_rides_take_cost_and_names_from_receipts(db):
    assert store_download(db, "u1", parse_download_csv(DOWNLOAD)) == 4
    assert store_download(db, "u1", parse_download_csv(DOWNLOAD)) == 0
    sender = "Lyft Bike Receipts <no-reply@updates.lyftbikes.com>"
    store_emails(
        db,
        "u1",
        [
            e
            for e in (
                from_message(_message(RIDE_2026, sender, "<r1@x>")),
                from_message(_message(RIDE_WITH_EXTRAS, sender, "<r2@x>")),
                from_message(_message(RIDE_2021, sender, "<r3@x>")),
            )
            if e
        ],
    )

    built = rebuild(db)
    bikes = sorted(
        (b for b in built.boardings if b.source == "lyft"), key=lambda b: b.ts
    )
    got = [(b.ts, b.fare, b.location, b.end_location) for b in bikes]
    assert got == [
        # The 2021 receipt is older than anything in this download.
        (
            datetime(2021, 7, 3, 19, 1),
            6.73,
            "22nd St Caltrain Station",
            "Harrison St at 20th St",
        ),
        # The short ride keeps no receipt: the 6:03 PM one is closer to the next.
        # It is priced at that receipt's $0.17 a minute for 1 minute, plus tax.
        (
            datetime(2026, 12, 3, 18, 2, 5),
            0.18,
            "Haight St at Lyon St",
            "Haight St at Lyon St",
        ),
        (
            datetime(2026, 12, 3, 18, 3, 41),
            3.32,
            "Market St at 10th St",
            "Valencia St at 16th St",
        ),
        (
            datetime(2026, 12, 8, 23, 59, 40),
            5.08,
            "Page St at Masonic Ave",
            "100 Main St",
        ),
    ]
    assert [b.fare_estimated for b in bikes] == [False, True, False, False]
    rows = db.execute(
        "SELECT ts, station_id, end_station_id FROM boardings"
        " WHERE source = 'lyft' ORDER BY ts"
    ).fetchall()
    # A receipt-only ride's docks come from its station names.
    assert all(rows[0][1:])
    assert [tuple(r[1:]) for r in rows[1:]] == [
        (HAIGHT, HAIGHT),
        (MARKET_10TH, None),  # left away from any dock
        (HAIGHT, MARKET_10TH),
    ]


def test_importing_gives_the_rider_one_lyft_bike_card(db):
    store_download(db, "u1", parse_download_csv(DOWNLOAD))
    sender = "Lyft Bike Receipts <no-reply@updates.lyftbikes.com>"
    store_emails(db, "u1", [from_message(_message(RIDE_2026, sender, "<c@x>"))])
    rows = db.execute(
        "SELECT account_number, card_name, kind FROM clipper_cards WHERE user_id = 'u1'"
    ).fetchall()
    assert [tuple(r) for r in rows] == [(bike_account("u1"), "Lyft Bike", "lyft")]


def test_flags_lyft_emails_no_parser_recognizes(db):
    sender = "Lyft Bike Receipts <no-reply@updates.lyftbikes.com>"
    redesigned = RIDE_2026.replace("Receipt #", "Ride ID").replace("Your Trip", "")
    bodies = [RIDE_2026, RENEWAL, WEEKLY, redesigned]
    store_emails(
        db,
        "u1",
        [
            from_message(_message(body, sender, f"<{n}@x>"))
            for n, body in enumerate(bodies)
        ],
    )
    assert [m for m, _ in unreadable_emails(db)] == ["<3@x>"]


def test_one_riders_bad_rows_never_stop_the_rebuild(db):
    """Stored input is untrusted: a bad row is skipped, not fatal for everyone."""
    store_download(db, "u1", parse_download_csv(DOWNLOAD))
    db.execute(
        "INSERT INTO raw_lyft_ride (user_id, reserved_at, cancelled_at, unlocked_at,"
        " dropped_off_at, start_lat, start_lng, destination_lat, destination_lng,"
        " distance_travelled_meters) VALUES"
        " ('u1', '', '', 'invalid', 'nope', 'nan', '1e999', '', '', '')"
    )
    db.commit()
    impossible = RIDE_2026.replace("DECEMBER 3, 2026", "FEBRUARY 30, 2026")
    sender = "Lyft Bike Receipts <no-reply@updates.lyftbikes.com>"
    store_emails(db, "u1", [from_message(_message(impossible, sender, "<bad@x>"))])
    built = rebuild(db)
    assert len([b for b in built.boardings if b.source == "lyft"]) == 3
    assert [m for m, _ in unreadable_emails(db)] == ["<bad@x>"]


def test_upload_refuses_rows_whose_times_are_not_times():
    bad = DOWNLOAD + ",,,yesterday,37.7,-122.4,37.7,-122.4,\n"
    with pytest.raises(DownloadError, match="isn't a time"):
        parse_download_csv(bad)


def test_parses_a_group_ride_receipt_with_its_rider():
    ride = parse_ride(GROUP_SAM)
    assert ride is not None
    assert ride.rider == "Sam"
    assert ride.bike == "555-0002"
    assert ride.start_location == "Duboce Park"
    assert ride.end_location == "Ferry Building"
    assert ride.end == datetime(2026, 12, 5, 14, 22)
    assert ride.total == 2.21
    assert parse_ride(RIDE_2026).rider is None


def test_parses_a_cancelled_reservation_in_local_time():
    sent = datetime(2026, 12, 6, 17, 1, tzinfo=UTC)
    held = parse_reservation(RESERVATION_CANCELLED, sent)
    assert held is not None
    assert held.ts == datetime(2026, 12, 6, 9, 0)  # its header, not when sent
    assert held.total == 0.55
    assert held.receipt == "3000000000000000001"
    assert parse_ride(RESERVATION_CANCELLED) is None
    assert parse_reservation(RIDE_WITH_EXTRAS, sent) is None


def test_drops_lyft_emails_that_are_not_receipts():
    sender = "Lyft Bike <no-reply@updates.lyftbikes.com>"
    msg = _message(NEW_LOGIN, sender, "<login@x>")
    msg.replace_header("Subject", "New Login")
    assert from_message(msg) is None


def test_group_ride_is_the_riders_own_receipt_and_guests_are_spend(db):
    db.execute("UPDATE users SET name = 'Pat Rider' WHERE id = 'u1'")
    sender = "Lyft Bike Receipts <no-reply@updates.lyftbikes.com>"
    # Sam's receipt and the reservation forwarded twice count once.
    bodies = [GROUP_PAT, GROUP_SAM, RESERVATION_CANCELLED, GROUP_SAM]
    bodies.append(RESERVATION_CANCELLED)
    store_emails(
        db,
        "u1",
        [from_message(_message(b, sender, f"<g{n}@x>")) for n, b in enumerate(bodies)],
    )
    assert unreadable_emails(db) == []

    built = rebuild(db)
    bikes = [b for b in built.boardings if b.source == "lyft"]
    assert [(b.ts.hour, b.fare) for b in bikes] == [(14, 2.21)]
    spend = sorted(
        (p.kind, p.product, p.amount) for p in built.purchases if p.source == "lyft"
    )
    assert spend == [
        ("adjustment", BIKE_GUEST_RIDE, 2.21),
        ("adjustment", BIKE_RESERVATION, 0.55),
    ]


def test_group_rider_falls_back_to_the_name_on_most_receipts(db):
    """No name on file: the payer is on every group ride, guests come and go."""
    sender = "Lyft Bike Receipts <no-reply@updates.lyftbikes.com>"
    later = GROUP_PAT.replace("DECEMBER 5", "DECEMBER 9").replace(
        "2000000000000000001", "2000000000000000009"
    )
    bodies = [GROUP_PAT, GROUP_SAM, later]
    store_emails(
        db,
        "u1",
        [from_message(_message(b, sender, f"<f{n}@x>")) for n, b in enumerate(bodies)],
    )
    built = rebuild(db)
    assert len([b for b in built.boardings if b.source == "lyft"]) == 2
    guests = [p for p in built.purchases if p.product == BIKE_GUEST_RIDE]
    assert len(guests) == 1


PINK = RIDE_2026.replace("Member savings", "Lyft Pink savings")
NYC = (
    "MARCH 3, 2025 AT 6:22 PM Thanks for riding with us! 627-0000 Unlock fee $4.99"
    " Ebike ride ($0.38 per min for 6 min) $2.28 NYC Sales Tax $0.65 Visa"
    " Billed at end of day $7.92 Members pay $1.63 for this ride. Join and save."
    " Your Trip 1 Av & E 9 St Start 6:22 pm 2 Av & E 9 St End 6:28 pm"
    " Question about charges? Receipt # 4000000000000000001"
)


def test_savings_lines_are_not_read_as_the_total():
    for body, cost in ((PINK, 3.32), (NYC, 7.92)):
        ride = parse_ride(body)
        assert ride is not None
        assert (ride.cost, ride.total) == (cost, cost)


def test_the_shared_lyft_address_only_counts_for_bike_rides():
    sender = "Lyft <no-reply@lyftmail.com>"
    assert from_message(_message(PINK, sender, "<p@x>")) is not None
    car = "Thanks for riding with Pat! Receipt # 1 Lyft fare $20.00"
    assert from_message(_message(car, sender, "<c@x>")) is None


def test_rides_outside_the_bay_area_are_left_out(db):
    times = "2025-03-03 23:28:00 UTC,2025-03-03 23:22:00 UTC"
    rows = (
        DOWNLOAD.splitlines()[0] + f"\n,,{times},40.7288,-73.9857,40.7300,-73.9870,\n"
    )
    store_download(db, "u1", parse_download_csv(rows))
    mail = from_message(_message(NYC, "Lyft <no-reply@lyftmail.com>", "<n@x>"))
    assert mail is not None
    store_emails(db, "u1", [mail])
    built = rebuild(db)
    assert [b for b in built.boardings if b.source == "lyft"] == []


HISTORY = """Completed rides
December 3, 2026
Price: $3.32
Start Time: 6:03 PM
Duration: 18 min
111-2222
December 3, 2026
Price: $0.00
Start Time: 6:02 PM
Duration: 45 sec
12345
December 2, 2026
Price: $5.10
Start Time: 9:00 AM
Duration: 1 hr, 2 min
Show More
"""


def test_reads_the_ride_history_page():
    rows = parse_history(HISTORY)
    assert [(r["price"], r["bike"]) for r in rows] == [
        ("$3.32", "111-2222"),
        ("$0.00", "12345"),
        ("$5.10", ""),
    ]
    assert [history_minutes(r["duration"]) for r in rows] == [18, 0, 62]


def test_history_prices_rides_with_no_receipt(db):
    store_download(db, "u1", parse_download_csv(DOWNLOAD))
    mail = from_message(_message(RIDE_2026, "no-reply@updates.lyftbikes.com", "<r@x>"))
    assert mail is not None
    store_emails(db, "u1", [mail])
    assert store_history(db, "u1", parse_history(HISTORY)) == 3
    assert store_history(db, "u1", parse_history(HISTORY)) == 0
    built = rebuild(db)
    bikes = sorted(
        (b for b in built.boardings if b.source == "lyft"), key=lambda b: b.ts
    )
    assert [(b.ts.day, b.fare, b.fare_estimated) for b in bikes] == [
        (2, 5.10, False),  # in the history only
        (3, 0.00, False),  # a free ride, not an estimate
        (3, 3.32, False),  # its receipt, counted once
        (8, 2.59, True),  # in neither: 10 min ridden, 4 reserved
    ]
