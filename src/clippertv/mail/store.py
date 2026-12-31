"""What riders chose to get, and every email sent so far."""

from __future__ import annotations

import secrets
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from clippertv.data.db import Read


@dataclass(frozen=True)
class Switch:
    title: str
    about: str


# The switches in Settings, by their column in ``email_settings``.
SWITCHES = {
    "month": Switch("Your month", "Your rides, spending and race, once a month"),
    "race": Switch("Races", "When someone wants to race you or uses your link"),
    "account": Switch(
        "Clipper account", "When your rides first arrive, or when there’s a problem"
    ),
}

MAX_ATTEMPTS = 5
# A send that never reported back may still be running this long.
CLAIM_HOLDS = timedelta(minutes=10)
# Resend remembers an idempotency key for a day. Past that, sending again could
# be a second copy, so a send that never reported back is left alone.
SAFE_TO_REPEAT = timedelta(hours=23)


def _stamp(at: datetime) -> str:
    return at.strftime("%Y-%m-%d %H:%M:%S")


@dataclass(frozen=True)
class MailSettings:
    """A rider's switches. ``token`` is None until they're first needed."""

    user_id: str
    token: str | None = None
    off: frozenset[str] = frozenset()


@dataclass(frozen=True)
class Logged:
    """One thing a rider was emailed about."""

    key: str
    user_id: str
    kind: str
    status: str  # "sending", "sent", "failed" (try again) or "refused"
    attempts: int
    at: datetime  # naive UTC

    def settled(self, now: datetime) -> bool:
        """Whether it's been dealt with, or is being dealt with right now."""
        if self.status == "failed":
            return self.attempts >= MAX_ATTEMPTS
        if self.status == "sending":
            return not CLAIM_HOLDS < now - self.at < SAFE_TO_REPEAT
        return True


def _settings(row: Sequence[Any]) -> MailSettings:
    off = {name for name, on in zip(SWITCHES, row[2:], strict=True) if not on}
    return MailSettings(row[0], row[1], frozenset(off))


_COLUMNS = f"user_id, token, {', '.join(SWITCHES)}"


def settings_read(user_id: str) -> Read[MailSettings]:
    return Read(
        f"SELECT {_COLUMNS} FROM email_settings WHERE user_id = ?",
        [user_id],
        2 + len(SWITCHES),
        lambda rows: _settings(rows[0]) if rows else MailSettings(user_id),
    )


def all_settings_read() -> Read[dict[str, MailSettings]]:
    return Read(
        f"SELECT {_COLUMNS} FROM email_settings",
        [],
        2 + len(SWITCHES),
        lambda rows: {r[0]: _settings(r) for r in rows},
    )


def log_read() -> Read[list[Logged]]:
    return Read(
        "SELECT key, user_id, kind, status, attempts, at FROM email_log",
        [],
        6,
        lambda rows: [Logged(*r[:5], datetime.fromisoformat(r[5])) for r in rows],
    )


def settings_by_token(db: Any, token: str) -> MailSettings | None:
    row = db.execute(
        f"SELECT {_COLUMNS} FROM email_settings WHERE token = ?", [token]
    ).fetchone()
    return _settings(row) if row else None


def ensure_token(db: Any, user_id: str) -> str:
    """The secret in the rider's unsubscribe links, made on first use."""
    db.execute(
        "INSERT INTO email_settings (user_id, token) VALUES (?, ?)"
        " ON CONFLICT DO NOTHING",
        [user_id, secrets.token_urlsafe(24)],
    )
    db.commit()
    row = db.execute(
        "SELECT token FROM email_settings WHERE user_id = ?", [user_id]
    ).fetchone()
    return row[0]


def set_switch(db: Any, user_id: str, switch: str, on: bool) -> None:
    if switch not in SWITCHES:
        raise ValueError(f"No such email switch: {switch}")
    ensure_token(db, user_id)
    db.execute(
        f"UPDATE email_settings SET {switch} = ? WHERE user_id = ?", [int(on), user_id]
    )
    db.commit()


def claim(db: Any, keys: Sequence[str], user_id: str, kind: str, now: datetime) -> bool:
    """Take these keys for a send; False if any was sent or is being sent.

    Done before sending: after a crash in between, nothing tells whether the
    email went, and one missing is better than two.
    """
    mine = uuid.uuid4().hex
    for key in keys:
        db.execute(
            "INSERT INTO email_log (key, user_id, kind, status, claim, at)"
            " VALUES (?, ?, ?, 'sending', ?, ?)"
            " ON CONFLICT (key) DO UPDATE SET status = 'sending',"
            " claim = excluded.claim, attempts = attempts + 1, at = excluded.at"
            " WHERE (status = 'failed' AND attempts < ?)"
            " OR (status = 'sending' AND at < ? AND at > ?)",
            [
                key,
                user_id,
                kind,
                mine,
                _stamp(now),
                MAX_ATTEMPTS,
                _stamp(now - CLAIM_HOLDS),
                _stamp(now - SAFE_TO_REPEAT),
            ],
        )
    row = db.execute("SELECT COUNT(*) FROM email_log WHERE claim = ?", [mine])
    if row.fetchone()[0] == len(keys):
        db.commit()
        return True
    db.rollback()
    return False


def finish(
    db: Any, keys: Sequence[str], status: str, now: datetime, provider_id: str = ""
) -> None:
    marks = ", ".join("?" * len(keys))
    db.execute(
        "UPDATE email_log SET status = ?, at = ?, provider_id = ?"
        f" WHERE key IN ({marks})",
        [status, _stamp(now), provider_id or None, *keys],
    )
    db.commit()


def release(db: Any, keys: Sequence[str]) -> None:
    """Undo a claim: it certainly wasn't sent, through no fault of its own."""
    marks = ", ".join("?" * len(keys))
    db.execute(
        "UPDATE email_log SET status = 'failed', attempts = attempts - 1"
        f" WHERE key IN ({marks})",
        [*keys],
    )
    db.commit()
