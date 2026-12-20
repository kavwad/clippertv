"""Forwarded receipts at <token>@clippertv.app (made-up mail)."""

from email.message import EmailMessage
from unittest.mock import patch

import libsql
import pytest
from fastapi.testclient import TestClient

from clippertv.data.db import Database
from clippertv.data.migrate import migrate
from clippertv.ingest.tap import receive, renew_token, tap_address, token_of
from clippertv.web.deps import get_db
from clippertv.web.inbound import RECIPIENT_HEADER
from clippertv.web.main import app
from tests.ingest.test_lyft_bike import RIDE_2026

DOMAIN = "example.com"
LYFT = "Lyft Bike Receipts <no-reply@updates.lyftbikes.com>"


def _mail(sender: str, body: str, subject: str = "Ride Receipt", mid="<a@x>"):
    msg = EmailMessage()
    msg["From"] = sender
    msg["To"] = "someone@example.com"
    msg["Subject"] = subject
    msg["Date"] = "Fri, 04 Dec 2026 02:30:34 +0000"
    msg["Message-ID"] = mid
    msg.set_content(body)
    return msg.as_bytes()


@pytest.fixture
def db():
    conn = libsql.connect(":memory:")
    migrate(conn)
    conn.execute("INSERT INTO users (id, email) VALUES ('u1', 'a@x')")
    conn.commit()
    return Database(lambda: conn)


def _to(db, user="u1"):
    return tap_address(db, user).address(DOMAIN)


def test_token_of_takes_only_our_domain():
    assert token_of("Abc23@EXAMPLE.com", DOMAIN) == "abc23"
    assert token_of("<abc23@example.com>", DOMAIN) == "abc23"
    assert token_of("abc23@tap.example.com", DOMAIN) is None
    assert token_of("a.b@example.com", DOMAIN) is None


def test_address_is_stable_until_renewed(db):
    first = _to(db)
    assert _to(db) == first
    assert renew_token(db, "u1").address(DOMAIN) != first


def test_auto_forwarded_receipt_is_stored_once(db):
    to = _to(db)
    assert receive(db, to, _mail(LYFT, RIDE_2026), DOMAIN) == "stored"
    assert receive(db, to, _mail(LYFT, RIDE_2026), DOMAIN) == "duplicate"
    assert tap_address(db, "u1").last_receipt_at is not None


def test_a_receipt_forwarded_by_hand_is_read(db):
    body = (
        "---------- Forwarded message ---------\n"
        "From: Lyft Bike Receipts <no-reply@updates.lyftbikes.com>\n"
        f"Date: Thu, Dec 3, 2026 at 6:30 PM\n\n{RIDE_2026}"
    )
    mail = _mail("Rider <rider@gmail.com>", body, "Fwd: Ride Receipt")
    assert receive(db, _to(db), mail, DOMAIN) == "stored"


def test_a_receipt_forwarded_by_hand_from_gmail_html_is_read(db):
    # Gmail's HTML forward wraps the quoted address in its own tags.
    html = (
        '<div class="gmail_attr">---------- Forwarded message ---------<br>'
        'From: <strong class="gmail_sendername">Lyft Bike Receipts</strong> '
        '<span>&lt;<a href="mailto:no-reply@updates.lyftbikes.com">'
        "no-reply@updates.lyftbikes.com</a>&gt;</span><br>"
        "Date: Thu, Dec 3, 2026 at 6:30 PM<br></div>"
        f"<div>{RIDE_2026}</div>"
    )
    msg = EmailMessage()
    msg["From"] = "Rider <rider@gmail.com>"
    msg["Subject"] = "Fwd: Ride Receipt"
    msg["Date"] = "Fri, 04 Dec 2026 02:30:34 +0000"
    msg["Message-ID"] = "<fwd@x>"
    msg.set_content("see below")
    msg.add_alternative(html, subtype="html")
    assert receive(db, _to(db), msg.as_bytes(), DOMAIN) == "stored"


def test_other_mail_and_unknown_addresses(db):
    to = _to(db)
    assert receive(db, to, _mail("x@shop.com", "Sale!"), DOMAIN) == "ignored"
    stranger = f"zzzzzzzzzz@{DOMAIN}"
    assert receive(db, stranger, _mail(LYFT, RIDE_2026), DOMAIN) == "unknown-address"
    old = to
    receive(db, to, _mail(LYFT, RIDE_2026), DOMAIN)
    # A new address starts fresh, so Settings polls for its Gmail code again.
    assert renew_token(db, "u1").last_receipt_at is None
    assert receive(db, old, _mail(LYFT, RIDE_2026), DOMAIN) == "unknown-address"


def test_gmail_confirmation_code_is_kept_for_settings(db):
    mail = _mail(
        "Gmail Team <forwarding-noreply@google.com>",
        "Confirmation code: 123456789",
        "(#123456789) Gmail Forwarding Confirmation"
        " - Receive Mail from rider@gmail.com",
    )
    assert receive(db, _to(db), mail, DOMAIN) == "confirmation"
    tap = tap_address(db, "u1")
    assert (tap.confirm_code, tap.confirm_from) == ("123456789", "rider@gmail.com")


def test_gmail_confirmation_link_is_kept_for_settings(db):
    """Gmail now sends a link (in an href, with &amp;) and no code."""
    msg = EmailMessage()
    msg["From"] = "Gmail Team <forwarding-noreply@google.com>"
    msg["Subject"] = "Gmail Forwarding Confirmation - Receive Mail from rider@gmail.com"
    msg.set_content("rider@gmail.com has requested to forward mail to you.")
    msg.add_alternative(
        '<p>Click <a href="https://mail-settings.google.com/mail/vf-%5Babc%5D-x'
        '?a=1&amp;b=2">here</a> to confirm.</p>',
        subtype="html",
    )
    to = _to(db)
    assert receive(db, to, msg.as_bytes(), DOMAIN) == "confirmation"
    tap = tap_address(db, "u1")
    assert tap.confirm_url == (
        "https://mail-settings.google.com/mail/vf-%5Babc%5D-x?a=1&b=2"
    )
    assert (tap.confirm_code, tap.confirm_from) == (None, "rider@gmail.com")
    assert renew_token(db, "u1").confirm_url is None


def test_a_confirmation_link_elsewhere_is_ignored(db):
    mail = _mail(
        "Gmail Team <forwarding-noreply@google.com>",
        "Confirm: https://mail-settings.google.com.example.net/mail/vf-x",
        "Gmail Forwarding Confirmation - Receive Mail from rider@gmail.com",
    )
    assert receive(db, _to(db), mail, DOMAIN) == "ignored"
    assert tap_address(db, "u1").confirm_url is None


@patch("clippertv.web.inbound.request_rebuild")
def test_inbound_endpoint(rebuild_soon, db, monkeypatch):
    from clippertv.web import inbound

    monkeypatch.setattr(inbound.EnvConfig, "INBOUND_SECRET", "s3cret")
    monkeypatch.setattr(inbound.EnvConfig, "TAP_DOMAIN", DOMAIN)
    app.dependency_overrides[get_db] = lambda: db
    try:
        client = TestClient(app)
        to = _to(db)

        def post(secret, recipient, raw):
            return client.post(
                "/inbound/email",
                content=raw,
                headers={
                    "authorization": f"Bearer {secret}",
                    RECIPIENT_HEADER: recipient,
                },
            )

        assert post("wrong", to, _mail(LYFT, RIDE_2026)).status_code == 401
        assert post("s3cret", f"nobody@{DOMAIN}", b"x").status_code == 404
        r = post("s3cret", to, _mail(LYFT, RIDE_2026))
        assert (r.status_code, r.json()) == (200, {"outcome": "stored"})
        rebuild_soon.assert_called_once()
        assert post("s3cret", to, _mail(LYFT, RIDE_2026)).json() == {
            "outcome": "duplicate"
        }
        assert rebuild_soon.call_count == 1
    finally:
        app.dependency_overrides.clear()


@patch("clippertv.web.inbound.request_rebuild")
def test_without_a_secret_the_token_is_the_credential(_rebuild, db, monkeypatch):
    from clippertv.web import inbound

    monkeypatch.setattr(inbound.EnvConfig, "INBOUND_SECRET", None)
    monkeypatch.setattr(inbound.EnvConfig, "TAP_DOMAIN", DOMAIN)
    app.dependency_overrides[get_db] = lambda: db
    try:
        client = TestClient(app)

        def post(recipient):
            return client.post(
                "/inbound/email",
                content=_mail(LYFT, RIDE_2026),
                headers={RECIPIENT_HEADER: recipient},
            )

        assert post(f"guessed1234@{DOMAIN}").status_code == 404
        assert post(_to(db)).json() == {"outcome": "stored"}
    finally:
        app.dependency_overrides.clear()


def test_tap_address_is_made_once_then_only_read(db):
    first = tap_address(db, "u1")
    # Settings calls this on every view; the read-only preview needs it to
    # write nothing once the address exists.
    with patch.object(db, "transaction", side_effect=AssertionError("wrote")):
        assert tap_address(db, "u1") == first
