"""User and Clipper card data access layer."""

import json
import re
import secrets
import unicodedata
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from ..auth.crypto import CredentialEncryption
from ..ingest.clipper import AccountCard
from .db import Read, read_all
from .models import Acquaintance, ClipperCard, ComparisonShare, ShareView, User

NEWS_REMEMBERED = 100  # dismissed news keys kept per rider


def _parse_dt(val) -> datetime:
    return datetime.fromisoformat(val) if val else datetime.now()


def _parse_optional_dt(val) -> datetime | None:
    return datetime.fromisoformat(val) if val else None


def _parse_list(val) -> list[str] | None:
    if not val:
        return None
    try:
        cats = json.loads(val)
        return cats if isinstance(cats, list) else None
    except (json.JSONDecodeError, TypeError):
        return None


def _row_to_user(row) -> User:
    """Map a row from the full user SELECT to a User model.

    Expected columns: id, email, name, credentials_encrypted,
    needs_reauth, created_at, updated_at,
    last_fetched_at, fetch_failures, handle, news_from, news_seen, catch_up_at,
    bike_member_since, clipper_card_count, orders_fetched_at, race_code,
    name_shown, import_done_at, import_seen_at
    """
    return User(
        id=row[0],
        email=row[1],
        name=row[2],
        credentials_encrypted=row[3],
        needs_reauth=bool(row[4]),
        created_at=_parse_dt(row[5]),
        updated_at=_parse_dt(row[6]),
        last_fetched_at=_parse_optional_dt(row[7]),
        fetch_failures=row[8] or 0,
        handle=row[9],
        news_from=_parse_optional_dt(row[10]),
        news_seen=_parse_list(row[11]) or [],
        catch_up_at=_parse_optional_dt(row[12]),
        bike_member_since=row[13],
        clipper_card_count=row[14],
        orders_fetched_at=_parse_optional_dt(row[15]),
        race_code=row[16],
        name_shown=None if row[17] is None else bool(row[17]),
        import_done_at=_parse_optional_dt(row[18]),
        import_seen_at=_parse_optional_dt(row[19]),
    )


_USER_COLUMNS = (
    "id, email, name, credentials_encrypted, needs_reauth,"
    " created_at, updated_at, last_fetched_at, fetch_failures,"
    " handle, news_from, news_seen, catch_up_at, bike_member_since,"
    " clipper_card_count, orders_fetched_at, race_code, name_shown,"
    " import_done_at, import_seen_at"
)


def _row_to_card(row) -> ClipperCard:
    return ClipperCard(
        id=row[0],
        user_id=row[1],
        account_number=row[2],
        card_name=row[3],
        created_at=_parse_dt(row[4]),
        hidden=bool(row[5]),
        kind=row[6],
        uploaded_at=_parse_optional_dt(row[7]),
        card_type=row[8],
    )


_CARD_COLUMNS = (
    "id, user_id, account_number, card_name, created_at, hidden, kind, uploaded_at,"
    " card_type"
)


def _cards_read(where: str, params: list) -> Read[list[ClipperCard]]:
    """Cards matching ``where``, oldest first."""
    return Read(
        f"SELECT {_CARD_COLUMNS} FROM clipper_cards WHERE {where}",
        params,
        _width(_CARD_COLUMNS),
        lambda rows: [_row_to_card(r) for r in sorted(rows, key=lambda r: r[4] or "")],
    )


BANK_ACCOUNT_PREFIX = "bank-"


def _row_to_share(row) -> ComparisonShare:
    return ComparisonShare(
        id=row[0],
        inviter_user_id=row[1],
        invitee_email=row[2],
        invitee_user_id=row[3],
        status=row[4],
        created_at=_parse_dt(row[5]),
        via_handle=row[6],
        accepted_at=_parse_optional_dt(row[7]),
        told=bool(row[8]),
        kind=row[9],
        owner_told=bool(row[10]),
    )


_SHARE_COLUMNS = (
    "id, inviter_user_id, invitee_email, invitee_user_id, status, created_at,"
    " via_handle, accepted_at, told, kind, owner_told"
)

InviteResult = Literal[
    "invited", "accepted", "already_invited", "already_linked", "self"
]
RaceState = Literal["open", "own", "asked", "linked"]

_HANDLE = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,28}[a-z0-9])?")

# What a rider with no name yet gets.
_DEFAULT_HANDLE = re.compile(r"rider\d*")


# What a card is called until its rider names it.
_UNNAMED_CARD = re.compile(r"Card \d+")


class HandleError(ValueError):
    """Why a race link name can't be used, in words for the rider."""


# Every table keyed by a card's account number: raw sources, then derived.
_RIDE_TABLES = (
    "raw_csv",
    "raw_statement",
    "raw_monthly",
    "raw_bankcard",
    "raw_orders",
    "card_checks",
    "manual_trips",
    "trips",
    "boardings",
    "purchases",
    "monthly_totals",
)


@dataclass(frozen=True)
class Sharing:
    """Who a user races, has asked and has been asked by, each oldest first."""

    incoming: list[ShareView]
    outgoing: list[ShareView]
    links: list[ShareView]

    def news_for(self, user: User) -> list[ShareView]:
        """Races ``user`` doesn't know have started.

        They asked or picked and were accepted, or someone used their link.
        """
        return [
            v
            for v in self.links
            if not (
                v.share.told
                if v.share.inviter_user_id == user.id
                else v.share.owner_told
            )
        ]


@dataclass(frozen=True)
class People:
    """Who a rider may know, for them to pick from: their friends' friends."""

    known: list[Acquaintance]
    # Friends' friends in all, named or not.
    total: int

    @property
    def unnamed(self) -> int:
        """How many haven't chosen to show their name."""
        return self.total - sum(p.friend is not None for p in self.known)


def _other_as_seen(
    share: ComparisonShare, other: User, *, mine: bool
) -> tuple[User, str | None]:
    """The other person in a share as this user knows them, and their email.

    ``mine``: this user is the inviter. The email is None if they never
    learned it.
    """
    if mine and share.via_handle is not None:
        return other.seen_by_asker(share.via_handle), None
    if not mine and share.kind != "ask":
        return other.seen_by_asker(""), None
    return other, other.email


def _width(columns: str) -> int:
    return columns.count(",") + 1


def _normalize_email(email: str) -> str:
    return email.strip().lower()


class UserStore:
    """Manage user accounts and Clipper cards."""

    def __init__(self, client, crypto: CredentialEncryption):
        self.client = client
        self.crypto = crypto

    @classmethod
    def from_env(cls) -> "UserStore":
        """Build a UserStore from environment config."""
        from ..config import EnvConfig
        from .db import get_database

        enc_key = EnvConfig.ENCRYPTION_KEY
        if not enc_key:
            raise ValueError("ENCRYPTION_KEY must be set")
        return cls(
            client=get_database(),
            crypto=CredentialEncryption(encryption_key=enc_key),
        )

    # --- Users ---

    def create_user(self, email: str) -> User:
        """Register a new user, identified by their sign-in email.

        Sign-in happens at Cloudflare Access, so there is no password here;
        Clipper credentials are added later with ``set_clipper_credentials``.
        """
        email = email.strip().lower()
        if self.get_user_by_email(email):
            raise ValueError(f"User with email {email} already exists")

        user_id = str(uuid.uuid4())
        now = datetime.now().isoformat()
        self.client.execute(
            """
            INSERT INTO users
                (id, email, name, credentials_encrypted,
                 needs_reauth, created_at, updated_at)
            VALUES (?, ?, NULL, NULL, 0, ?, ?)
            """,
            [user_id, email, now, now],
        )
        self.client.commit()
        # Everyone has a race link; giving a name renames it (set_first_name).
        self.claim_handle(user_id, "")
        user = self.get_user_by_id(user_id)
        assert user is not None
        return user

    def get_or_create_user_by_email(self, email: str) -> User:
        """Return the user for a signed-in email, creating it on first visit.

        Two first requests can race to create the same user; the loser of the
        insert (UNIQUE on email) reads the winner's row instead.
        """
        user = self.get_user_by_email(email)
        if user:
            return user
        try:
            return self.create_user(email)
        except ValueError:
            user = self.get_user_by_email(email)
            if user is None:
                raise
            return user

    def get_user_by_email(self, email: str) -> User | None:
        """Find user by email address (case-insensitive)."""
        result = self.client.execute(
            f"SELECT {_USER_COLUMNS} FROM users WHERE lower(email) = ?",
            [_normalize_email(email)],
        )
        row = result.fetchone()
        return _row_to_user(row) if row else None

    def get_rider(self, email: str) -> tuple[User, list[ClipperCard]]:
        """The user for a signed-in email and all their cards, in one round trip.

        A first visit creates the user, who has no cards yet.
        """
        mine = "(SELECT id FROM users WHERE lower(email) = ?)"
        email = _normalize_email(email)
        users, cards = read_all(
            self.client,
            Read(
                f"SELECT {_USER_COLUMNS} FROM users WHERE lower(email) = ?",
                [email],
                _width(_USER_COLUMNS),
                lambda rows: [_row_to_user(r) for r in rows],
            ),
            _cards_read(f"user_id = {mine}", [email]),
        )
        if users:
            return users[0], cards
        return self.get_or_create_user_by_email(email), []

    def get_riders(self) -> list[tuple[User, list[ClipperCard]]]:
        """Every user who has cards, with all their cards."""
        users, cards = read_all(self.client, *self.everyone_reads())
        owned = [(u, [c for c in cards if c.user_id == u.id]) for u in users]
        return [(user, mine) for user, mine in owned if mine]

    def everyone_reads(self) -> tuple[Read[list[User]], Read[list[ClipperCard]]]:
        """Every user, and every card."""
        users = Read(
            f"SELECT {_USER_COLUMNS} FROM users",
            [],
            _width(_USER_COLUMNS),
            lambda rows: [_row_to_user(r) for r in rows],
        )
        return users, _cards_read("1", [])

    def get_user_by_id(self, user_id: str) -> User | None:
        """Find user by ID."""
        result = self.client.execute(
            f"SELECT {_USER_COLUMNS} FROM users WHERE id = ?",
            [user_id],
        )
        row = result.fetchone()
        return _row_to_user(row) if row else None

    def set_clipper_credentials(
        self, user_id: str, clipper_email: str, password: str
    ) -> None:
        """Store (encrypted) Clipper credentials and clear any re-login flag."""
        credentials_encrypted = self.crypto.encrypt_credentials(clipper_email, password)
        now = datetime.now().isoformat()
        self.client.execute(
            "UPDATE users SET credentials_encrypted = ?,"
            " needs_reauth = 0, fetch_failures = 0, updated_at = ? WHERE id = ?",
            [credentials_encrypted, now, user_id],
        )
        self.client.commit()

    def disconnect_clipper(self, user_id: str) -> None:
        """Forget the stored Clipper login; the daily import stops for this user.

        Cards and rides stay, so the dashboard still shows the history.
        """
        now = datetime.now().isoformat()
        self.client.execute(
            "UPDATE users SET credentials_encrypted = NULL, needs_reauth = 0,"
            " fetch_failures = 0, clipper_card_count = NULL, updated_at = ?"
            " WHERE id = ?",
            [now, user_id],
        )
        self.client.commit()

    def delete_user(self, user: User) -> list[str]:
        """Delete a user, their cards, shares and rides; return accounts erased.

        A card another user also has keeps its rides (they are that user's
        too); only the deleted user's link to it goes. Raw and derived rows go
        together, so nothing comes back on the next rebuild.
        """
        accounts = [
            c.account_number
            for c in self.get_user_clipper_cards(user.id, include_hidden=True)
        ]
        erase = []
        for account in accounts:
            row = self.client.execute(
                "SELECT COUNT(*) FROM clipper_cards"
                " WHERE account_number = ? AND user_id != ?",
                [account, user.id],
            ).fetchone()
            if not row or not row[0]:
                erase.append(account)
        for account in erase:
            for table in _RIDE_TABLES:
                self.client.execute(
                    f"DELETE FROM {table} WHERE account_number = ?", [account]
                )
        # Bank-card rows belong to their uploader, whatever card they sit on.
        self.client.execute("DELETE FROM raw_bankcard WHERE user_id = ?", [user.id])
        # So are Lyft Bike rides and receipts, and the forwarding address.
        for table in (
            "raw_lyft_email",
            "raw_lyft_ride",
            "raw_lyft_history",
            "tap_addresses",
        ):
            self.client.execute(f"DELETE FROM {table} WHERE user_id = ?", [user.id])
        # Emails: theirs, and those that told others about their race requests.
        self.client.execute("DELETE FROM email_settings WHERE user_id = ?", [user.id])
        self.client.execute(
            "DELETE FROM email_log WHERE user_id = ? OR key LIKE ? OR key LIKE ?",
            [user.id, f"race:%:{user.id}", f"joined:%:{user.id}"],
        )
        self.client.execute("DELETE FROM clipper_cards WHERE user_id = ?", [user.id])
        self.client.execute(
            "DELETE FROM comparison_shares WHERE inviter_user_id = ?"
            " OR invitee_user_id = ? OR invitee_email = ?",
            [user.id, user.id, _normalize_email(user.email)],
        )
        self.client.execute("DELETE FROM users WHERE id = ?", [user.id])
        self.client.commit()
        return erase

    def dismiss_news(self, user: User, keys: list[str]) -> None:
        """Remember news the rider has closed, so it isn't shown again."""
        seen = list(dict.fromkeys([*user.news_seen, *keys]))[-NEWS_REMEMBERED:]
        self.client.execute(
            "UPDATE users SET news_seen = ? WHERE id = ?", [json.dumps(seen), user.id]
        )
        self.client.commit()

    def set_bike_member_since(self, user_id: str, since: str | None) -> None:
        """Lyft Bike membership: its first day, 'never', or None (all along)."""
        self.client.execute(
            "UPDATE users SET bike_member_since = ? WHERE id = ?", [since, user_id]
        )
        self.client.commit()

    def update_user_name(self, user_id: str, name: str | None) -> None:
        """Set the display name other people see (None clears it)."""
        val = name.strip() if name and name.strip() else None
        now = datetime.now().isoformat()
        self.client.execute(
            "UPDATE users SET name = ?, updated_at = ? WHERE id = ?",
            [val, now, user_id],
        )
        self.client.commit()

    def set_first_name(self, user: User, name: str) -> bool:
        """Save the rider's name; return whether it changed their race link.

        A link still called rider, rider2... takes the name. One the rider
        chose, or turned off, stays as it is.
        """
        name = name.strip()[:50]
        self.update_user_name(user.id, name)
        if not name or not _DEFAULT_HANDLE.fullmatch(user.handle or ""):
            return False
        self.claim_handle(user.id, name)
        return True

    def get_user_by_handle(self, handle: str) -> User | None:
        """Find the user whose race link has this name (any case)."""
        row = self.client.execute(
            f"SELECT {_USER_COLUMNS} FROM users WHERE handle = ?",
            [handle.strip().lower()],
        ).fetchone()
        return _row_to_user(row) if row else None

    def set_handle(self, user_id: str, handle: str) -> None:
        """Set the name in the user's race link; blank turns the link off.

        A new name keeps the link's code. Turning the link off drops it, so the
        links sent before then never start a race again.

        Raises HandleError if the name isn't allowed or someone else has it.
        """
        val = handle.strip().lower() or None
        if val is not None and not _HANDLE.fullmatch(val):
            raise HandleError(
                "Use up to 30 letters, numbers and hyphens, with no hyphen at"
                " either end."
            )

        def taken() -> bool:
            owner = self.get_user_by_handle(val) if val else None
            return owner is not None and owner.id != user_id

        if taken():
            raise HandleError(f"{val} is taken. Try another.")
        try:
            self.client.execute(
                "UPDATE users SET"
                " race_code = CASE WHEN ? THEN COALESCE(race_code, ?) END,"
                " handle = ?, updated_at = ? WHERE id = ?",
                [
                    val is not None,
                    secrets.token_hex(5),
                    val,
                    datetime.now().isoformat(),
                    user_id,
                ],
            )
            self.client.commit()
        except ValueError:
            # Someone else took it since the check (UNIQUE on handle).
            if not taken():
                raise
            raise HandleError(f"{val} is taken. Try another.") from None

    def free_handle(self, name: str) -> str:
        """The race link name for a name: "Sam Lee" -> sam, or sam2, sam3...

        Only the first word is used: anyone can open the link.
        """
        first = "".join(name.split()[:1])
        plain = unicodedata.normalize("NFKD", first).encode("ascii", "ignore").decode()
        base = re.sub(r"[^a-z0-9]+", "-", re.sub(r"['’]", "", plain.lower()))
        # Room for a number within the 30 characters a handle can have.
        base = base[:26].strip("-") or "rider"
        rows = self.client.execute(
            "SELECT handle FROM users WHERE handle LIKE ?", [f"{base}%"]
        ).fetchall()
        taken = {row[0] for row in rows}
        number = 1
        while (handle := base if number == 1 else f"{base}{number}") in taken:
            number += 1
        return handle

    def claim_handle(self, user_id: str, name: str) -> str:
        """Give the user the free race link name for their first name."""
        for _ in range(5):
            handle = self.free_handle(name)
            try:
                self.set_handle(user_id, handle)
            except HandleError:
                continue  # Someone took it in between: number again.
            return handle
        raise RuntimeError("Couldn't find a free race link name")

    def set_needs_reauth(self, user_id: str, value: bool) -> None:
        """Toggle the needs_reauth flag on a user."""
        self.client.execute(
            "UPDATE users SET needs_reauth = ? WHERE id = ?",
            [int(value), user_id],
        )
        self.client.commit()

    def record_fetch_success(self, user_id: str, at: datetime) -> None:
        """Note a successful Clipper fetch (``at`` in UTC); clear failure state.

        The first one also marks where the rider's news starts, and is the end
        of an import they may be waiting to hear about.
        """
        stamp = at.strftime("%Y-%m-%d %H:%M:%S")
        self.client.execute(
            "UPDATE users SET last_fetched_at = ?, fetch_failures = 0,"
            " needs_reauth = 0, news_from = COALESCE(news_from, ?),"
            " import_done_at = CASE WHEN last_fetched_at IS NULL THEN ?"
            " ELSE import_done_at END WHERE id = ?",
            [stamp, stamp, stamp, user_id],
        )
        self.client.commit()

    def start_catch_up(self, user_id: str, at: datetime) -> None:
        """Note that a fetch of the days the user missed is starting (UTC)."""
        self.client.execute(
            "UPDATE users SET catch_up_at = ?, fetch_failures = 0 WHERE id = ?",
            [at.strftime("%Y-%m-%d %H:%M:%S"), user_id],
        )
        self.client.commit()

    def finish_catch_up(self, user_id: str) -> None:
        """The missed days are in, and on the dashboard."""
        self.client.execute(
            "UPDATE users SET catch_up_at = NULL WHERE id = ?", [user_id]
        )
        self.client.commit()

    def mark_import_seen(self, user_id: str, at: datetime) -> None:
        """The rider has the dashboard open (UTC). Counts once it has Clipper rides."""
        self.client.execute(
            "UPDATE users SET import_seen_at = ? WHERE id = ? AND EXISTS"
            " (SELECT 1 FROM clipper_cards c"
            " JOIN raw_csv r ON r.account_number = c.account_number"
            " WHERE c.user_id = users.id AND c.kind = 'clipper')",
            [at.strftime("%Y-%m-%d %H:%M:%S"), user_id],
        )
        self.client.commit()

    def forget_last_fetch(self, user_id: str) -> None:
        """Start over: a different Clipper account needs its whole history."""
        self.client.execute(
            "UPDATE users SET last_fetched_at = NULL, catch_up_at = NULL,"
            " clipper_card_count = NULL, orders_fetched_at = NULL,"
            " import_done_at = NULL, import_seen_at = NULL WHERE id = ?",
            [user_id],
        )
        self.client.commit()

    def clear_fetch_failures(self, user_id: str) -> None:
        """Forget failed Clipper fetches: a new try is starting."""
        self.client.execute(
            "UPDATE users SET fetch_failures = 0 WHERE id = ?", [user_id]
        )
        self.client.commit()

    def record_fetch_failure(self, user_id: str, *, flag_reauth_at: int | None) -> int:
        """Count a failed Clipper fetch; return how many have failed in a row.

        With ``flag_reauth_at``, the user is asked to reconnect Clipper once
        that many fetches have failed in a row.
        """
        self.client.execute(
            "UPDATE users SET fetch_failures = fetch_failures + 1 WHERE id = ?",
            [user_id],
        )
        row = self.client.execute(
            "SELECT fetch_failures FROM users WHERE id = ?", [user_id]
        ).fetchone()
        failures = int(row[0]) if row else 0
        if flag_reauth_at is not None and failures >= flag_reauth_at:
            self.client.execute(
                "UPDATE users SET needs_reauth = 1 WHERE id = ?", [user_id]
            )
        self.client.commit()
        return failures

    def get_all_users_with_credentials(self) -> list[User]:
        """Get all users that have stored Clipper credentials."""
        result = self.client.execute(
            f"SELECT {_USER_COLUMNS} FROM users"
            " WHERE credentials_encrypted IS NOT NULL"
            " ORDER BY created_at ASC",
        )
        return [_row_to_user(row) for row in result.fetchall()]

    def decrypt_user_credentials(self, user: User) -> dict | None:
        """Decrypt Clipper credentials from a User object."""
        if not user.credentials_encrypted:
            return None
        return self.crypto.decrypt_credentials(user.credentials_encrypted)

    # --- Clipper Cards ---

    def discover_and_sync_cards(
        self,
        user_id: str,
        account_numbers: list[str],
        names: Mapping[str, str | None] | None = None,
    ) -> list[ClipperCard]:
        """Create card records for newly discovered account numbers.

        Skips account numbers that already exist for this user.
        A card goes by its name at Clipper (``names``), else a generated one
        ("Card 1", "Card 2", ...); one renamed here keeps that name. A hidden
        card counts as existing, so the import never brings it back.
        Returns all cards for the user after sync.
        """
        if self.get_user_by_id(user_id) is None:
            return []  # deleted while an import was running
        existing = self.get_user_clipper_cards(user_id, include_hidden=True)
        existing_accounts = {c.account_number for c in existing}
        names = names or {}
        for card in existing:
            name = names.get(card.account_number)
            if (
                name
                and card.kind == "clipper"
                and _UNNAMED_CARD.fullmatch(card.card_name)
                and name != card.card_name
            ):
                self.client.execute(
                    "UPDATE clipper_cards SET card_name = ? WHERE id = ?",
                    [name, card.id],
                )
        next_num = sum(1 for c in existing if c.kind == "clipper") + 1

        for acct in account_numbers:
            if acct in existing_accounts:
                continue
            card_id = str(uuid.uuid4())
            now = datetime.now().isoformat()
            self.client.execute(
                """
                INSERT INTO clipper_cards
                    (id, user_id, account_number, card_name, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                [card_id, user_id, acct, names.get(acct) or f"Card {next_num}", now],
            )
            next_num += 1

        self.client.commit()
        return self.get_user_clipper_cards(user_id, include_hidden=True)

    def sync_listed_cards(self, user_id: str, listed: list[AccountCard]) -> None:
        """Match a rider's cards to the ones their Clipper account lists."""
        self.discover_and_sync_cards(
            user_id,
            [c.account_number for c in listed],
            {c.account_number: c.nickname for c in listed},
        )
        self.client.execute(
            "UPDATE users SET clipper_card_count = ?"
            " WHERE id = ? AND clipper_card_count IS NOT ?",
            [len(listed), user_id, len(listed)],
        )
        self.client.commit()

    def set_card_type(self, card_id: str, card_type: str) -> None:
        """Keep Clipper's name for the fares a card gets."""
        self.client.execute(
            "UPDATE clipper_cards SET card_type = ? WHERE id = ?",
            [card_type, card_id],
        )
        self.client.commit()

    def record_orders_fetched(self, user_id: str, at: datetime) -> None:
        """Note when a rider's Clipper order history was last read."""
        self.client.execute(
            "UPDATE users SET orders_fetched_at = ? WHERE id = ?",
            [at.strftime("%Y-%m-%d %H:%M:%S"), user_id],
        )
        self.client.commit()

    def create_bank_card(self, user_id: str, card_name: str) -> ClipperCard:
        """Add a contactless bank card, named by the rider.

        Nothing about the real card is stored: its account_number is a
        made-up id that only ties uploaded trips to this row.
        """
        card_id = str(uuid.uuid4())
        account = BANK_ACCOUNT_PREFIX + uuid.uuid4().hex[:12]
        self.client.execute(
            """
            INSERT INTO clipper_cards
                (id, user_id, account_number, card_name, created_at, kind)
            VALUES (?, ?, ?, ?, ?, 'bank')
            """,
            [card_id, user_id, account, card_name, datetime.now().isoformat()],
        )
        self.client.commit()
        card = self.get_clipper_card(card_id)
        assert card is not None
        return card

    def bank_card_rides(self, user_id: str) -> dict[str, tuple[str, str, int]]:
        """account -> (first ride, last ride, rides) for the user's bank cards."""
        return self.bank_card_rides_read(user_id).run(self.client)

    def bank_card_rides_read(
        self, user_id: str
    ) -> Read[dict[str, tuple[str, str, int]]]:
        return Read(
            """
            SELECT b.account_number, MIN(b.start_datetime),
                   MAX(b.start_datetime), COUNT(*)
            FROM raw_bankcard b
            JOIN clipper_cards c ON c.account_number = b.account_number
            WHERE b.user_id = ? AND c.user_id = b.user_id AND c.kind = 'bank'
            GROUP BY b.account_number
            """,
            [user_id],
            4,
            lambda rows: {r[0]: (r[1], r[2], r[3]) for r in rows},
        )

    def lyft_rides(self, user_id: str) -> tuple[str, str, int] | None:
        """(first unlock, last unlock, rides) from the user's Lyft download."""
        return self.lyft_rides_read(user_id).run(self.client)

    def lyft_rides_read(self, user_id: str) -> Read[tuple[str, str, int] | None]:
        return Read(
            "SELECT MIN(unlocked_at), MAX(unlocked_at), COUNT(*) FROM raw_lyft_ride"
            " WHERE user_id = ? AND unlocked_at != ''",
            [user_id],
            3,
            lambda rows: (rows[0][0], rows[0][1], rows[0][2]) if rows[0][2] else None,
        )

    def get_clipper_card(self, card_id: str) -> ClipperCard | None:
        """Get Clipper card by ID."""
        result = self.client.execute(
            f"SELECT {_CARD_COLUMNS} FROM clipper_cards WHERE id = ?",
            [card_id],
        )
        row = result.fetchone()
        return _row_to_card(row) if row else None

    def get_user_clipper_cards(
        self, user_id: str, *, include_hidden: bool = False
    ) -> list[ClipperCard]:
        """A user's Clipper cards, oldest first; hidden ones only if asked."""
        hidden = "" if include_hidden else " AND hidden = 0"
        result = self.client.execute(
            f"SELECT {_CARD_COLUMNS} FROM clipper_cards"
            f" WHERE user_id = ?{hidden} ORDER BY created_at ASC",
            [user_id],
        )
        return [_row_to_card(row) for row in result.fetchall()]

    def has_clipper_rides(self, user_id: str) -> bool:
        """Whether Clipper has ever sent this user a ride (hidden cards count)."""
        row = self.client.execute(
            "SELECT EXISTS (SELECT 1 FROM clipper_cards c"
            " JOIN raw_csv r ON r.account_number = c.account_number"
            " WHERE c.user_id = ? AND c.kind = 'clipper')",
            [user_id],
        ).fetchone()
        return bool(row and row[0])

    def update_card_name(self, card_id: str, card_name: str) -> None:
        """Rename a Clipper card."""
        self.client.execute(
            "UPDATE clipper_cards SET card_name = ? WHERE id = ?",
            [card_name, card_id],
        )
        self.client.commit()

    def mark_uploaded(self, card_id: str, at: datetime) -> None:
        """Count a bank card's rides as known up to ``at`` (UTC)."""
        self.client.execute(
            "UPDATE clipper_cards SET uploaded_at = ? WHERE id = ?",
            [at.strftime("%Y-%m-%d %H:%M:%S"), card_id],
        )
        self.client.commit()

    def set_card_hidden(self, card_id: str, hidden: bool) -> None:
        """Hide a card from the dashboard, or show it again. Nothing is deleted."""
        self.client.execute(
            "UPDATE clipper_cards SET hidden = ? WHERE id = ?",
            [int(hidden), card_id],
        )
        self.client.commit()

    # --- Comparison sharing ---

    def _get_share(self, share_id: str) -> ComparisonShare | None:
        result = self.client.execute(
            f"SELECT {_SHARE_COLUMNS} FROM comparison_shares WHERE id = ?",
            [share_id],
        )
        row = result.fetchone()
        return _row_to_share(row) if row else None

    def _linked_users(self, user_id: str) -> list[tuple[str, str | None]]:
        """(id, link) of users with an accepted share with this user, oldest first.

        ``link`` is their race link's name, if this user asked through it.
        """
        result = self.client.execute(
            "SELECT CASE WHEN inviter_user_id = ? THEN invitee_user_id"
            " ELSE inviter_user_id END,"
            " CASE WHEN inviter_user_id = ? THEN via_handle END"
            " FROM comparison_shares"
            " WHERE status = 'accepted'"
            " AND (inviter_user_id = ? OR invitee_user_id = ?)"
            " ORDER BY created_at ASC",
            [user_id] * 4,
        )
        return [(row[0], row[1]) for row in result.fetchall() if row[0]]

    def race_state(self, user: User, owner: User) -> RaceState:
        """Where ``user`` stands with the owner of a race link they opened."""
        if user.id == owner.id:
            return "own"
        if owner.id in dict(self._linked_users(user.id)):
            return "linked"
        asked = self.client.execute(
            "SELECT 1 FROM comparison_shares WHERE status = 'pending'"
            " AND inviter_user_id = ? AND invitee_email = ?",
            [user.id, _normalize_email(owner.email)],
        ).fetchone()
        return "asked" if asked else "open"

    def invite_to_compare(
        self,
        inviter: User,
        email: str,
        *,
        via_handle: str | None = None,
        kind: Literal["ask", "pick"] = "ask",
    ) -> InviteResult:
        """Invite someone, by email, to a mutual comparison link.

        The invite is stored against the email whether or not an account
        exists, so the result never reveals whether one does. If the invitee
        already invited the inviter, that invite is accepted instead.
        ``via_handle`` is the invitee's race link, when that's how they asked.
        """
        target = _normalize_email(email)
        if target == _normalize_email(inviter.email):
            return "self"

        result = self.client.execute(
            f"SELECT {_SHARE_COLUMNS} FROM comparison_shares"
            " WHERE inviter_user_id = ? AND invitee_email = ?",
            [inviter.id, target],
        )
        row = result.fetchone()
        if row:
            existing = _row_to_share(row)
            if existing.status == "accepted":
                return "already_linked"
            return "already_invited"

        # A share in the other direction: they invited us (or we're linked).
        result = self.client.execute(
            "SELECT s.id, s.inviter_user_id, s.invitee_email, s.invitee_user_id,"
            " s.status, s.created_at, s.via_handle, s.accepted_at, s.told,"
            " s.kind, s.owner_told"
            " FROM comparison_shares s JOIN users u ON u.id = s.inviter_user_id"
            " WHERE lower(u.email) = ? AND s.invitee_email = ?",
            [target, _normalize_email(inviter.email)],
        )
        row = result.fetchone()
        if row:
            reverse = _row_to_share(row)
            if reverse.status == "accepted":
                return "already_linked"
            self.accept_invite(inviter, reverse.id)
            return "accepted"

        self.client.execute(
            "INSERT INTO comparison_shares"
            " (id, inviter_user_id, invitee_email, status, created_at, via_handle,"
            " kind) VALUES (?, ?, ?, 'pending', ?, ?, ?)",
            [
                str(uuid.uuid4()),
                inviter.id,
                target,
                datetime.now().isoformat(),
                via_handle,
                kind,
            ],
        )
        self.client.commit()
        return "invited"

    def accept_invite(self, user: User, share_id: str) -> bool:
        """Accept a pending invite addressed to this user's email."""
        share = self._get_share(share_id)
        if (
            not share
            or share.status != "pending"
            or share.invitee_email != _normalize_email(user.email)
        ):
            return False
        self.client.execute(
            "UPDATE comparison_shares SET status = 'accepted',"
            " invitee_user_id = ?, accepted_at = ? WHERE id = ?",
            [user.id, datetime.now().isoformat(), share_id],
        )
        self.client.commit()
        return True

    def join_race(self, user: User, owner: User) -> bool:
        """Start racing the owner of a race link opened with its code.

        They sent it, which is their yes. False if the two already race.
        """
        if user.id == owner.id or owner.id in dict(self._linked_users(user.id)):
            return False
        theirs = self._pending_between(owner, user)
        if theirs:
            return self.accept_invite(user, theirs)
        now = datetime.now().isoformat()
        # An ask or a pick of theirs from before starts now.
        self.client.execute(
            "INSERT INTO comparison_shares"
            " (id, inviter_user_id, invitee_email, invitee_user_id, status,"
            " created_at, accepted_at, via_handle, told, kind, owner_told)"
            " VALUES (?, ?, ?, ?, 'accepted', ?, ?, ?, 1, 'link', 0)"
            " ON CONFLICT (inviter_user_id, invitee_email) DO UPDATE SET"
            " invitee_user_id = excluded.invitee_user_id, status = 'accepted',"
            " accepted_at = excluded.accepted_at, told = 1, owner_told = 0,"
            " via_handle = excluded.via_handle, kind = 'link'"
            " WHERE status = 'pending'",
            [
                str(uuid.uuid4()),
                user.id,
                _normalize_email(owner.email),
                owner.id,
                now,
                now,
                owner.handle or "",
            ],
        )
        self.client.commit()
        return True

    def _pending_between(self, inviter: User, invitee: User) -> str | None:
        """The id of an ask or pick from one to the other, still unanswered."""
        row = self.client.execute(
            "SELECT id FROM comparison_shares WHERE status = 'pending'"
            " AND inviter_user_id = ? AND invitee_email = ?",
            [inviter.id, _normalize_email(invitee.email)],
        ).fetchone()
        return row[0] if row else None

    def set_name_shown(self, user_id: str, shown: bool) -> None:
        """Whether friends' friends see the rider's first name and can pick them."""
        self.client.execute(
            "UPDATE users SET name_shown = ? WHERE id = ?", [int(shown), user_id]
        )
        self.client.commit()

    def people_read(self, user: User) -> Read[list[tuple[str, str | None, str]]]:
        """Friends' friends, once per friend shared: id, name if shown, friend's id.

        Not the user, nor anyone they already race.
        """
        friends = (
            "SELECT CASE WHEN inviter_user_id = ? THEN invitee_user_id"
            " ELSE inviter_user_id END AS id FROM comparison_shares"
            " WHERE status = 'accepted'"
            " AND (inviter_user_id = ? OR invitee_user_id = ?)"
        )
        mine = [user.id] * 3
        pairs = (
            "SELECT inviter_user_id AS friend, invitee_user_id AS other"
            " FROM comparison_shares WHERE status = 'accepted'"
            " UNION SELECT invitee_user_id, inviter_user_id"
            " FROM comparison_shares WHERE status = 'accepted'"
        )
        return Read(
            "SELECT u.id, CASE WHEN u.name_shown = 1 THEN u.name END, p.friend"
            f" FROM ({pairs}) p JOIN users u ON u.id = p.other"
            f" WHERE p.friend IN ({friends}) AND u.id != ? AND u.id NOT IN ({friends})",
            [*mine, user.id, *mine],
            3,
            lambda rows: [(r[0], r[1], r[2]) for r in rows],
        )

    def people_from(
        self,
        user: User,
        sharing: Sharing,
        rows: list[tuple[str, str | None, str]],
    ) -> People:
        """Who the user may know, those who picked them first, then by name.

        Names go both ways: someone who doesn't show theirs sees nobody's,
        only who has picked them.
        """
        picked = {v.other_id: v.share.id for v in sharing.outgoing}
        picked_you = {v.other_id: v for v in sharing.incoming if v.share.kind == "pick"}
        friends = {v.other_id: v.other_label for v in sharing.links}
        known: dict[str, Acquaintance] = {}
        for other_id, name, friend_id in sorted(rows, key=lambda r: (r[0], r[2])):
            if other_id in known or not (name and name.strip() and user.name_shown):
                continue
            theirs = picked_you.pop(other_id, None)
            known[other_id] = Acquaintance(
                id=other_id,
                name=name.split()[0],
                friend=friends.get(friend_id),
                state="picked_you"
                if theirs
                else ("picked" if other_id in picked else "open"),
                share_id=picked.get(other_id),
            )
        # They picked the user, then stopped showing their name (or the user did).
        for other_id, view in picked_you.items():
            known[other_id or ""] = Acquaintance(
                id=other_id or "", name=view.other_label, state="picked_you"
            )
        order = sorted(
            known.values(), key=lambda p: (p.state != "picked_you", p.name.lower())
        )
        return People(order, len({row[0] for row in rows}))

    def get_people(self, user: User) -> People:
        """Who the user may know, in one round trip."""
        shares, people, rows = read_all(
            self.client, *self.sharing_reads(user), self.people_read(user)
        )
        return self.people_from(user, self.sharing_from(user, shares, people), rows)

    def pick(self, user: User, other_id: str) -> InviteResult | None:
        """Pick someone the user may know; if they picked each other, they race.

        None if that person isn't on the user's list.
        """
        if other_id not in {p.id for p in self.get_people(user).known}:
            return None
        other = self.get_user_by_id(other_id)
        if other is None:
            return None
        theirs = self._pending_between(other, user)
        if theirs:
            self.accept_invite(user, theirs)
            return "accepted"
        return self.invite_to_compare(
            user, other.email, via_handle=other.handle or "", kind="pick"
        )

    def unpick(self, user: User, other_id: str) -> None:
        """Take a pick back, unless it has started a race."""
        self.client.execute(
            "DELETE FROM comparison_shares WHERE status = 'pending'"
            " AND inviter_user_id = ? AND invitee_email ="
            " (SELECT lower(email) FROM users WHERE id = ?)",
            [user.id, other_id],
        )
        self.client.commit()

    def mark_told(self, user: User, share_ids: list[str]) -> None:
        """The user has seen that these races have started."""
        for share_id in share_ids:
            self.client.execute(
                "UPDATE comparison_shares SET owner_told = 1"
                " WHERE id = ? AND invitee_user_id = ? AND status = 'accepted'",
                [share_id, user.id],
            )
            self.client.execute(
                "UPDATE comparison_shares SET told = 1"
                " WHERE id = ? AND inviter_user_id = ? AND status = 'accepted'",
                [share_id, user.id],
            )
        self.client.commit()

    def remove_share(self, user: User, share_id: str) -> bool:
        """Cancel, decline or unlink a share. Either side may remove it."""
        share = self._get_share(share_id)
        if not share:
            return False
        is_party = (
            share.inviter_user_id == user.id
            or share.invitee_user_id == user.id
            or share.invitee_email == _normalize_email(user.email)
        )
        if not is_party:
            return False
        self.client.execute("DELETE FROM comparison_shares WHERE id = ?", [share_id])
        self.client.commit()
        return True

    def get_sharing(self, user: User) -> Sharing:
        """The user's links and pending invites, both ways, in one round trip."""
        shares, people = read_all(self.client, *self.sharing_reads(user))
        return self.sharing_from(user, shares, people)

    def sharing_reads(
        self, user: User
    ) -> tuple[Read[list[ComparisonShare]], Read[list[User]]]:
        """The user's shares, and everyone else in them (for ``sharing_from``)."""
        involved = (
            "((status = 'pending' AND (invitee_email = ? OR inviter_user_id = ?))"
            " OR (status = 'accepted'"
            " AND (inviter_user_id = ? OR invitee_user_id = ?)))"
        )
        mine = [_normalize_email(user.email), user.id, user.id, user.id]
        shares = Read(
            f"SELECT {_SHARE_COLUMNS} FROM comparison_shares WHERE {involved}",
            mine,
            _width(_SHARE_COLUMNS),
            lambda rows: [
                _row_to_share(r) for r in sorted(rows, key=lambda r: r[5] or "")
            ],
        )
        people = Read(
            f"SELECT {_USER_COLUMNS} FROM users WHERE"
            f" id IN (SELECT inviter_user_id FROM comparison_shares WHERE {involved})"
            f" OR id IN (SELECT invitee_user_id FROM comparison_shares"
            f" WHERE {involved})"
            # They asked through a link and never learned the email.
            " OR lower(email) IN (SELECT invitee_email FROM comparison_shares"
            " WHERE status = 'pending' AND inviter_user_id = ?"
            " AND via_handle IS NOT NULL)",
            [*mine, *mine, user.id],
            _width(_USER_COLUMNS),
            lambda rows: [_row_to_user(r) for r in rows],
        )
        return shares, people

    def sharing_from(
        self, user: User, shares: list[ComparisonShare], people: list[User]
    ) -> Sharing:
        """Sort shares into links and invites, naming the other person in each."""
        by_id = {u.id: u for u in people}
        by_email = {u.email.lower(): u for u in people}
        sharing = Sharing([], [], [])
        for share in shares:
            if share.status == "accepted":
                mine = share.inviter_user_id == user.id
                other_id = share.invitee_user_id if mine else share.inviter_user_id
                other = by_id.get(other_id or "")
                if other is None:
                    continue
                other, email = _other_as_seen(share, other, mine=mine)
                sharing.links.append(
                    ShareView(
                        share=share,
                        other_label=other.public_label,
                        other_id=other.id,
                        other_email=email,
                    )
                )
                continue
            if share.invitee_email == _normalize_email(user.email):
                inviter = by_id.get(share.inviter_user_id)
                if inviter:
                    inviter, email = _other_as_seen(share, inviter, mine=False)
                    sharing.incoming.append(
                        ShareView(
                            share=share,
                            other_label=inviter.public_label,
                            other_id=inviter.id,
                            other_email=email,
                        )
                    )
            if share.inviter_user_id == user.id:
                label, email = share.invitee_email, share.invitee_email
                owner_id = None
                if share.via_handle is not None:
                    owner = by_email.get(share.invitee_email)
                    label = share.via_handle or "A friend"
                    if owner:
                        owner_id = owner.id
                        label = owner.seen_by_asker(share.via_handle).public_label
                    email = None
                sharing.outgoing.append(
                    ShareView(
                        share=share,
                        other_label=label,
                        other_id=owner_id,
                        other_email=email,
                    )
                )
        return sharing

    def get_incoming_invites(self, user: User) -> list[ShareView]:
        """Pending invites addressed to this user, with who sent them."""
        return self.get_sharing(user).incoming

    def get_outgoing_invites(self, user: User) -> list[ShareView]:
        """Pending invites this user sent."""
        return self.get_sharing(user).outgoing

    def get_links(self, user: User) -> list[ShareView]:
        """Accepted links this user is part of, with the other person."""
        return self.get_sharing(user).links

    def friends_cards_read(self, user: User) -> Read[list[ClipperCard]]:
        """The cards shown by everyone linked with this user (``racing_from``)."""
        return _cards_read(
            "hidden = 0 AND user_id IN ("
            "SELECT CASE WHEN inviter_user_id = ? THEN invitee_user_id"
            " ELSE inviter_user_id END FROM comparison_shares"
            " WHERE status = 'accepted'"
            " AND (inviter_user_id = ? OR invitee_user_id = ?))",
            [user.id] * 3,
        )

    def racing_from(
        self,
        user: User,
        cards: list[ClipperCard],
        shares: list[ComparisonShare],
        people: list[User],
        friends_cards: list[ClipperCard],
    ) -> list[tuple[User, list[ClipperCard]]]:
        """The viewer plus users linked with them, each with their cards.

        The viewer comes first, with ``cards``, then linked users in the order
        they linked. Users without cards are omitted. Nobody else is ever
        included.
        """
        by_id = {u.id: u for u in people}
        racing = {user.id: (user, cards)}
        for share in shares:
            if share.status != "accepted":
                continue
            asked = share.inviter_user_id == user.id
            friend = by_id.get(
                (share.invitee_user_id if asked else share.inviter_user_id) or ""
            )
            if friend is None:
                continue
            seen, _ = _other_as_seen(share, friend, mine=asked)
            theirs = [c for c in friends_cards if c.user_id == friend.id]
            seen = seen.model_copy(update={"linked_at": share.accepted_at})
            racing[friend.id] = seen, theirs
        return [(person, theirs) for person, theirs in racing.values() if theirs]

    def get_comparison_cards(
        self, user: User, cards: list[ClipperCard]
    ) -> list[tuple[User, list[ClipperCard]]]:
        """``racing_from``, read in one round trip."""
        shares, people, theirs = read_all(
            self.client, *self.sharing_reads(user), self.friends_cards_read(user)
        )
        return self.racing_from(user, cards, shares, people, theirs)
