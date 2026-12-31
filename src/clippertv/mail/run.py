"""Work out who is due an email, and send it.

The ``emails`` cron in ``modal_app.py`` runs this every morning after the
ingest, and again an hour later for whatever didn't go. ``import_email`` runs it
for one rider, a moment after their first import. By hand:

    uv run modal run modal_app.py::emails --only kavwad            # what's due
    uv run modal run modal_app.py::emails --only kavwad --samples  # one of each
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Collection, Iterable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Any

from clippertv import logs
from clippertv.config import EnvConfig
from clippertv.data.db import Read, read_all
from clippertv.data.models import ClipperCard, User
from clippertv.data.queries import QueryLayer
from clippertv.data.user_store import UserStore
from clippertv.mail import write
from clippertv.mail.month import build_month, previous
from clippertv.mail.render import Content, to_html, to_text
from clippertv.mail.rules import SWITCH_FOR, Ask, Due, Kind, Rider, due, local_day
from clippertv.mail.send import Message, Refused, Sender, Stopped, TryLater
from clippertv.mail.store import (
    Logged,
    MailSettings,
    all_settings_read,
    claim,
    ensure_token,
    finish,
    log_read,
    release,
)

# Off until the first emails have been read and approved: the cron then only
# logs who would have been sent what.
RIDERS_GET_EMAIL = False

DAILY_LIMIT = 90  # Resend's free plan stops at 100


@dataclass
class Report:
    sent: Counter[str] = field(default_factory=Counter)
    failed: Counter[str] = field(default_factory=Counter)
    to: list[tuple[str, str]] = field(default_factory=list)  # (user id, kind)
    left: int = 0  # due, but over the day's limit


@dataclass(frozen=True)
class _Letter:
    rider: Rider
    due: Due
    content: Content


# Race requests waiting for an answer, and races started through a rider's link
# that they haven't seen yet.
ASKED = "s.status = 'pending'"
JOINED = "s.status = 'accepted' AND s.kind = 'link' AND s.owner_told = 0"


def _asks_read(which: str) -> Read[list[tuple[str, Ask]]]:
    """(invitee's email, who asked or joined) for the shares matching ``which``."""
    return Read(
        "SELECT s.invitee_email, COALESCE(s.accepted_at, s.created_at),"
        " u.id, u.email, u.name, u.handle, s.kind"
        " FROM comparison_shares s JOIN users u ON u.id = s.inviter_user_id"
        f" WHERE {which}",
        [],
        7,
        lambda rows: [
            (row[0], _ask(*row[1:])) for row in sorted(rows, key=lambda r: r[1])
        ],
    )


def _ask(
    at: str, asker_id: str, email: str, name: str | None, handle: str | None, kind: str
) -> Ask:
    asker = User(id=asker_id, email=email, name=name, handle=handle)
    if kind != "ask":
        asker = asker.seen_by_asker("")  # the rider doesn't learn their email
    return Ask(asker_id, asker.public_label, _utc(at))


def _has_rides_read() -> Read[set[str]]:
    """Everyone Clipper has ever sent a ride for."""
    return Read(
        "SELECT DISTINCT c.user_id FROM clipper_cards c WHERE c.kind = 'clipper'"
        " AND EXISTS (SELECT 1 FROM raw_csv r"
        " WHERE r.account_number = c.account_number)",
        [],
        1,
        lambda rows: {row[0] for row in rows},
    )


def _utc(stamp: str) -> datetime:
    at = datetime.fromisoformat(stamp)
    return at.astimezone(UTC).replace(tzinfo=None) if at.tzinfo else at


def load_riders(store: UserStore) -> list[Rider]:
    """Everyone, in one round trip: someone without cards can be asked to race."""
    users, cards, settings, log, asks, joined, has_rides = read_all(
        store.client,
        *store.everyone_reads(),
        all_settings_read(),
        log_read(),
        _asks_read(ASKED),
        _asks_read(JOINED),
        _has_rides_read(),
    )
    return [
        _rider(user, cards, settings, log, asks, joined, user.id in has_rides)
        for user in sorted(users, key=lambda u: u.created_at)
    ]


def _rider(
    user: User,
    cards: Iterable[ClipperCard],
    settings: dict[str, MailSettings],
    log: Iterable[Logged],
    asks: Iterable[tuple[str, Ask]],
    joined: Iterable[tuple[str, Ask]],
    has_clipper_rides: bool,
) -> Rider:
    chosen = settings.get(user.id)
    mine = [c for c in cards if c.user_id == user.id]
    return Rider(
        user=user,
        cards=[c for c in mine if not c.hidden],
        has_clipper_rides=has_clipper_rides,
        asks=[ask for email, ask in asks if email == user.email.lower()],
        joined=[ask for email, ask in joined if email == user.email.lower()],
        log=[entry for entry in log if entry.user_id == user.id],
        off=chosen.off if chosen else frozenset(),
    )


def _manage_url(token: str, kind: Kind, site: str) -> str:
    return f"{site}/email/{token}?kind={SWITCH_FOR[kind]}"


def _unsubscribe_url(token: str, kind: Kind, site: str) -> str:
    return f"{site}/email/{token}/unsubscribe?kind={SWITCH_FOR[kind]}"


def compose(
    rider: Rider,
    what: Due,
    store: UserStore,
    ql: QueryLayer,
    now: datetime,
    site: str,
    token: str,
) -> Content | None:
    """The email, or None if there turns out to be nothing to say."""
    user, cards = rider.user, list(rider.cards)
    accounts = [c.account_number for c in cards]
    match what.kind:
        case "password":
            return write.password(user, site)
        case "import-failed":
            return write.import_failed(site)
        case "import-done":
            clipper = [c.account_number for c in cards if c.kind == "clipper"]
            months = [b for b in ql.monthly_by_category(clipper) if b.count]
            if not months:
                return None  # they've hidden the card
            first = min(b.period for b in months)
            return write.import_done(sum(b.count for b in months), first, site)
        case "import-empty":
            return write.import_empty(site)
        case "race":
            return write.race(what.asks, site)
        case "joined":
            return write.joined(what.asks, site)
        case "upload":
            return write.upload(what.period, what.waiting_on, site)
        case "month":
            if ql.freshness(accounts).pending:
                return None  # an upload is on its way in; the next run has it
            month = build_month(
                user, cards, what.period, ql, store, local_day(now), what.waiting_on
            )
            if month is None:
                return None
            manage = _manage_url(token, "month", site)
            return write.month(
                month, site, manage=manage, first=rider.last("month") is None
            )


def _message(
    rider: Rider, kind: Kind, content: Content, key: str, token: str, site: str
) -> Message:
    manage = _manage_url(token, kind, site)
    return Message(
        to=rider.user.email,
        subject=content.subject,
        html=to_html(content, site=site, manage=manage),
        text=to_text(content, manage=manage),
        unsubscribe=_unsubscribe_url(token, kind, site),
        key=key,
    )


def _site() -> str:
    return EnvConfig.APP_URL.rstrip("/")


def run_emails(
    db: Any,
    store: UserStore,
    ql: QueryLayer,
    sender: Sender | None,
    now: datetime,
    *,
    only: str | None = None,
    kinds: Collection[Kind] | None = None,
    limit: int = DAILY_LIMIT,
) -> Report:
    """Send everyone the email they're due at ``now`` (naive UTC), if any.

    ``only`` is one user's id and ``kinds`` the only emails to consider. With
    no ``sender``, nothing is sent or stored: the report says what would be.
    """
    site, report = _site(), Report()
    riders = load_riders(store)
    ql = ql.snapshot(ql.rebuilt())
    letters = []
    for rider in riders:
        if only and rider.user.id != only:
            continue
        try:
            if letter := _letter(db, store, ql, rider, now, kinds, site, bool(sender)):
                letters.append(letter)
        except Exception as e:
            # One rider's odd data mustn't cost the others their email.
            logs.error("email.compose_failed", e, user_id=rider.user.id)
            report.failed["compose"] += 1

    # The day's limit goes to the emails that can't wait.
    letters.sort(key=lambda letter: SWITCH_FOR[letter.due.kind] == "month")
    day_ago = now - timedelta(days=1)
    gone = sum(
        1 for r in riders for e in r.log if e.status == "sent" and e.at > day_ago
    )
    room = max(0, limit - gone)
    report.left = len(letters[room:])
    for letter in letters[:room]:
        kind, user = letter.due.kind, letter.rider.user
        if sender and not _deliver(db, sender, letter, now, site, report):
            continue
        report.sent[kind] += 1
        report.to.append((user.id, kind))
    return report


def _letter(
    db: Any,
    store: UserStore,
    ql: QueryLayer,
    rider: Rider,
    now: datetime,
    kinds: Collection[Kind] | None,
    site: str,
    real: bool,
) -> _Letter | None:
    """The first email due that has something to say."""
    for what in due(rider, now):
        if kinds is not None and what.kind not in kinds:
            continue
        token = ensure_token(db, rider.user.id) if real else "token"
        if content := compose(rider, what, store, ql, now, site, token):
            return _Letter(rider, what, content)
    return None


def _deliver(
    db: Any, sender: Sender, letter: _Letter, now: datetime, site: str, report: Report
) -> bool:
    user, what = letter.rider.user, letter.due
    if not claim(db, what.keys, user.id, what.kind, now):
        return False
    key = "+".join(sorted(what.keys))
    token = ensure_token(db, user.id)
    message = _message(letter.rider, what.kind, letter.content, key, token, site)
    try:
        sent_id = sender.send(message)
    except Refused as e:
        finish(db, what.keys, "refused", now)
        logs.error("email.refused", e, user_id=user.id, kind=what.kind)
    except TryLater as e:
        finish(db, what.keys, "failed", now)
        logs.trouble("email_error", e)
    except Stopped:
        release(db, what.keys)
        raise
    else:
        finish(db, what.keys, "sent", now, sent_id)
        return True
    report.failed[what.kind] += 1
    return False


def send_samples(
    db: Any, store: UserStore, ql: QueryLayer, sender: Sender, now: datetime, only: str
) -> Report:
    """One of every email to one person, their own numbers where there are any.

    Nothing is remembered, so the real ones still come when they're due.
    """
    site, report = _site(), Report()
    [rider] = [r for r in load_riders(store) if r.user.id == only]
    ql = ql.snapshot(ql.rebuilt())
    token = ensure_token(db, only)
    today = local_day(now)
    # December's, once it's nearly over, so the recap can be seen in time.
    period = previous(f"{today:%Y-%m}")
    if today.month == 12:
        period = f"{today:%Y-%m}"
    fresh = replace(rider, log=())
    waiting = tuple(c for c in rider.cards if c.kind == "bank")[:1]
    asks = (Ask("", "Maya", now), Ask("", "Theo", now))
    whats = [
        Due("month", (), period),
        Due("race", (), asks=asks[:1]),
        Due("joined", (), asks=asks[1:]),
        Due("password", ()),
        Due("import-done", ()),
        Due("import-empty", ()),
        Due("import-failed", ()),
        *([Due("upload", (), period, waiting_on=waiting)] if waiting else []),
    ]
    for what in whats:
        if content := compose(fresh, what, store, ql, now, site, token):
            key = f"sample:{what.kind}:{only}:{now:%Y%m%d%H%M%S}"
            sender.send(_message(rider, what.kind, content, key, token, site))
            report.sent[what.kind] += 1
    return report


def find_user(store: UserStore, prefix: str) -> str:
    """The id of the one user whose sign-in email starts with ``prefix``."""
    wanted = prefix.strip().lower()
    users, _cards = read_all(store.client, *store.everyone_reads())
    found = [u.id for u in users if u.email.lower().startswith(wanted)]
    if len(found) != 1:
        raise ValueError(f"--only matches {len(found)} users; it must match one")
    return found[0]


def run(*, only: str = "", samples: bool = False) -> Report:
    """The ``emails`` job: one ``email.run`` event.

    By hand with ``only`` (the start of a sign-in email) it really sends, even
    while riders don't get any yet.
    """
    from clippertv.mail.send import get_sender

    store = UserStore.from_env()
    db, ql = store.client, QueryLayer(store.client)
    now = datetime.now(UTC).replace(tzinfo=None)
    user_id = find_user(store, only) if only else None
    live = RIDERS_GET_EMAIL or bool(user_id)
    with logs.event("email.run", live=live, by_hand=bool(only)) as ev:
        sender = get_sender() if live else None
        if samples:
            if not (user_id and sender):
                raise ValueError("--samples needs --only")
            report = send_samples(db, store, ql, sender, now, user_id)
        else:
            report = run_emails(db, store, ql, sender, now, only=user_id)
        ev.update(
            emails=dict(report.sent),
            failed=dict(report.failed),
            over_limit=report.left,
            to=report.to,
        )
    return report


def import_is_news(user_id: str) -> bool:
    """Whether a rider's first import just ended and they haven't seen it."""
    from clippertv.mail.rules import import_done

    store = UserStore.from_env()
    user = store.get_user_by_id(user_id)
    now = datetime.now(UTC).replace(tzinfo=None)
    if user is None:
        return False
    rider = Rider(user, has_clipper_rides=store.has_clipper_rides(user_id))
    return import_done(rider, now) is not None


def tell_import_done(user_id: str) -> Report:
    """Email one rider that their rides are in, unless they've seen it."""
    from clippertv.mail.send import get_sender

    store = UserStore.from_env()
    now = datetime.now(UTC).replace(tzinfo=None)
    with logs.event("email.import", user_id=user_id, live=RIDERS_GET_EMAIL) as ev:
        report = run_emails(
            store.client,
            store,
            QueryLayer(store.client),
            get_sender() if RIDERS_GET_EMAIL else None,
            now,
            only=user_id,
            kinds={"import-done"},
        )
        ev["emails"] = dict(report.sent)
    return report
