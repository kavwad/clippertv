"""Forwarded receipts: each rider's own address at the tap subdomain.

A rider forwards receipts (today Lyft Bike's) to ``<token>@clippertv.app``.
Cloudflare Email Routing hands every message for the domain to an Email Worker
(``workers/tap-email``), which forwards a few personal names and posts the raw
message and its envelope recipient for anything token-shaped to
``/inbound/email``. The token says whose mail it is, so a receipt can only ever
land in the account it was sent to, and a leaked address is fixed by issuing a
new token. Knowing a token lets anyone mail that rider receipts, which is the
same as emailing the address; it never reveals or changes another account.

Before Gmail auto-forwards to a new address it mails that address a
confirmation: once a code in the subject, now a link in the body. Whichever
it sent is kept here so Settings can show it to the rider.
"""

from __future__ import annotations

import email
import email.policy
import html
import re
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from email.utils import parseaddr

from clippertv import logs
from clippertv.data.db import Database, Read
from clippertv.ingest.lyft_bike import from_message, store_emails

# Lowercase letters and digits that can't be misread for one another.
_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"
TOKEN_LENGTH = 10
MAX_MESSAGE_BYTES = 2 * 1024 * 1024

GMAIL_CONFIRM_SENDER = "forwarding-noreply@google.com"
_GMAIL_CODE = re.compile(r"\(#(\d{6,12})\)")
_GMAIL_FROM = re.compile(r"Receive Mail from (\S+@\S+)")
# Only Google's own confirmation pages: Settings turns this into a link, so a
# made-up "confirmation" must not be able to point the rider anywhere else.
_GMAIL_LINK = re.compile(
    r"https://(?:mail-settings|mail)\.google\.com/mail/[^\s\"'<>]+"
)


@dataclass(frozen=True)
class GmailConfirmation:
    code: str | None
    url: str | None
    asking: str | None  # the Gmail address that wants to forward


def new_token() -> str:
    return "".join(secrets.choice(_ALPHABET) for _ in range(TOKEN_LENGTH))


@dataclass(frozen=True)
class TapAddress:
    token: str
    confirm_code: str | None
    confirm_from: str | None
    confirm_at: str | None
    last_receipt_at: str | None
    confirm_url: str | None = None

    def address(self, domain: str) -> str:
        return f"{self.token}@{domain}"

    @property
    def just_asked_to_confirm(self) -> bool:
        """Gmail's confirmation came in the last day and no receipt has since.

        Nothing says when a rider confirms, so the day keeps Settings from
        holding the Lyft Bike row open until their next bike ride.
        """
        if not self.confirm_at or (self.last_receipt_at or "") >= self.confirm_at:
            return False
        asked = datetime.fromisoformat(self.confirm_at).replace(tzinfo=UTC)
        return datetime.now(UTC) - asked < timedelta(days=1)


_COLUMNS = "token, confirm_code, confirm_from, confirm_at, last_receipt_at, confirm_url"


def tap_address(db: Database, user_id: str) -> TapAddress:
    """The rider's forwarding address, made on first use.

    Reads before it writes, so showing Settings to a rider who has an address
    writes nothing (the read-only preview depends on that).
    """
    read = tap_address_read(user_id)
    address = read.run(db)
    if address is None:
        with db.transaction():
            db.execute(
                "INSERT OR IGNORE INTO tap_addresses (user_id, token) VALUES (?, ?)",
                [user_id, new_token()],
            )
        address = read.run(db)
    if address is None:
        raise RuntimeError("The rider's forwarding address wasn't saved")
    return address


def tap_address_read(user_id: str) -> Read[TapAddress | None]:
    """The rider's forwarding address, or None before its first use."""
    return Read(
        f"SELECT {_COLUMNS} FROM tap_addresses WHERE user_id = ?",
        [user_id],
        len(_COLUMNS.split(",")),
        lambda rows: TapAddress(*rows[0]) if rows else None,
    )


def renew_token(db: Database, user_id: str) -> TapAddress:
    """A fresh address; mail to the old one is no longer accepted."""
    tap_address(db, user_id)
    with db.transaction():
        db.execute(
            "UPDATE tap_addresses SET token = ?, confirm_code = NULL,"
            " confirm_from = NULL, confirm_at = NULL, confirm_url = NULL,"
            " last_receipt_at = NULL"
            " WHERE user_id = ?",
            [new_token(), user_id],
        )
    return tap_address(db, user_id)


def token_of(recipient: str, domain: str) -> str | None:
    """The token in ``token@domain`` (any case), or None for another address."""
    local, _, host = parseaddr(recipient)[1].lower().rpartition("@")
    if host != domain.lower() or not re.fullmatch(r"[a-z0-9]+", local or ""):
        return None
    return local


def _raw_text(msg: EmailMessage) -> str:
    """Every text part as sent, HTML included, so links in hrefs are seen."""
    parts = []
    for part in msg.walk():
        if part.get_content_maintype() == "text":
            try:
                parts.append(str(part.get_content()))
            except (LookupError, ValueError):
                continue
    return html.unescape("\n".join(parts))


def gmail_confirmation(msg: EmailMessage) -> GmailConfirmation | None:
    """Gmail's forwarding confirmation: its code or link, and who is asking."""
    if parseaddr(str(msg.get("From", "")))[1].lower() != GMAIL_CONFIRM_SENDER:
        return None
    subject = str(msg.get("Subject", ""))
    code = _GMAIL_CODE.search(subject)
    link = _GMAIL_LINK.search(_raw_text(msg))
    if code is None and link is None:
        return None
    asking = _GMAIL_FROM.search(subject)
    return GmailConfirmation(
        code[1] if code else None,
        link[0] if link else None,
        asking[1] if asking else None,
    )


def receive(db: Database, recipient: str, raw: bytes, domain: str) -> str:
    """Handle one message for the tap domain; say what was done with it.

    Outcomes: ``unknown-address``, ``confirmation``, ``stored``, ``duplicate``
    or ``ignored`` (mail that isn't a receipt we read).
    """
    token = token_of(recipient, domain)
    row = (
        db.execute("SELECT user_id FROM tap_addresses WHERE token = ?", [token])
        if token
        else None
    )
    found = row.fetchone() if row is not None else None
    if found is None:
        return "unknown-address"
    user_id = found[0]
    logs.annotate(user_id=user_id)
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    assert isinstance(msg, EmailMessage)

    confirmation = gmail_confirmation(msg)
    if confirmation is not None:
        with db.transaction():
            db.execute(
                "UPDATE tap_addresses SET confirm_code = ?, confirm_url = ?,"
                " confirm_from = ?, confirm_at = datetime('now') WHERE user_id = ?",
                [confirmation.code, confirmation.url, confirmation.asking, user_id],
            )
        return "confirmation"

    receipt = from_message(msg)
    if receipt is None:
        sender = parseaddr(str(msg.get("From", "")))[1]
        # The sender's domain only, to spot a new kind of receipt.
        logs.annotate(tap_ignored_from="@" + sender.rpartition("@")[2])
        return "ignored"
    new = store_emails(db, user_id, [receipt])
    with db.transaction():
        db.execute(
            "UPDATE tap_addresses SET last_receipt_at = datetime('now')"
            " WHERE user_id = ?",
            [user_id],
        )
    return "stored" if new else "duplicate"
