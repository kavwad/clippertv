"""The words of each email."""

from __future__ import annotations

from collections.abc import Sequence

from clippertv.analytics.recap import Recap, Top
from clippertv.analytics.standings import Standing
from clippertv.data.models import ClipperCard, User
from clippertv.mail.month import Month, previous
from clippertv.mail.render import (
    INK,
    RED,
    YELLOW,
    Banner,
    Button,
    Content,
    Facts,
    Note,
    Part,
    Text,
    plain,
)
from clippertv.mail.rules import Ask, local_day
from clippertv.web.templating import month_name, short_day

ACCOUNT = "You get these when your rides first come in, or when they can’t."
RACE = "You get these when someone wants to race you or uses your race link."
MONTHLY = "You get this once a month."
INSTEAD = "This came instead of your monthly email."


def _count(n: int, what: str = "ride") -> str:
    return f"{n:,} {what}{'' if n == 1 else 's'}"


def _names(names: Sequence[str], most: int = 3) -> str:
    """'Maya', 'Maya and Theo', 'Maya, Theo and 3 others'."""
    if len(names) > most:
        left = len(names) - (most - 1)
        names = [*names[: most - 1], f"{left} others"]
    return " and ".join([", ".join(names[:-1]), names[-1]] if names[1:] else names)


def password(user: User, site: str) -> Content:
    last = user.last_fetched_at
    enter = "Enter your current clippercard.com password and"
    if last:
        behind = f"New rides stopped coming in on {short_day(local_day(last))}."
        text = f"{behind} {enter} we’ll get the ones you missed."
    else:
        text = f"{enter} your rides will start coming in."
    return Content(
        subject="ClipperTV can’t sign in to Clipper",
        preview=behind if last else text,
        parts=(
            Banner("Clipper turned down your password"),
            Text(text),
            Button("Update password", f"{site}/settings#clipper-account"),
        ),
        why=ACCOUNT,
    )


def import_failed(site: str) -> Content:
    return Content(
        subject="Your rides haven’t come in yet",
        preview="Clipper isn’t answering. We’ll try again tomorrow morning.",
        parts=(
            Banner("Clipper isn’t answering"),
            Text(
                "We’ll try to get your rides again tomorrow morning. You can also try"
                " now from your dashboard."
            ),
            Button("Open dashboard", f"{site}/"),
        ),
        why=ACCOUNT,
    )


def import_empty(site: str) -> Content:
    return Content(
        subject="We haven’t found any Clipper rides",
        preview="We’ll keep checking.",
        parts=(
            Banner("No rides found"),
            Text(
                "Clipper hasn’t sent us any rides, but we’ll keep checking. Tap a bank"
                " card or phone instead? Upload those rides in Settings."
            ),
            Button("Upload bank card rides", f"{site}/settings#bank-cards"),
        ),
        why=ACCOUNT,
    )


def import_done(rides: int, first: str, site: str) -> Content:
    """``first`` is the month of the oldest ride, 'YYYY-MM'."""
    since = f"Since {month_name(first)} {first[:4]}"
    return Content(
        subject="Your rides are in",
        preview=f"{_count(rides)} since {month_name(first)} {first[:4]}.",
        parts=(
            Banner(_count(rides), since, RED),
            Text("We’ll add new ones every morning."),
            Button("See your rides", f"{site}/"),
        ),
        why=ACCOUNT,
    )


def race(asks: Sequence[Ask], site: str) -> Content:
    names = [plain(a.name) or "A friend" for a in asks]
    who = _names(names)
    want = "wants" if len(names) == 1 else "want"
    return Content(
        subject=f"{who} {want} to race you",
        preview="See who rides more each month.",
        parts=(
            Banner(f"{who} {want} to race", "", YELLOW, INK),
            Text(
                "See who rides more each month. If you accept, they’ll see your name"
                " and ride totals, nothing else."
            ),
            Button("See request" if len(names) == 1 else "See requests", f"{site}/"),
        ),
        why=RACE,
    )


def joined(asks: Sequence[Ask], site: str) -> Content:
    who = _names([plain(a.name) or "a friend" for a in asks])
    used = "They used your race link"
    return Content(
        subject=f"You’re racing {who} now",
        preview=f"{used}.",
        parts=(
            Banner(f"You’re racing {who}", "", YELLOW, INK),
            Text(f"{used}, so you can see each other’s ride totals."),
            Note(
                "Not someone you know?",
                "Remove them in Settings",
                f"{site}/settings#friends",
            ),
            Button("See standings", f"{site}/"),
        ),
        why=RACE,
    )


def _through(card: ClipperCard) -> str:
    """'We have your Visa rides through Dec 15.'"""
    name = plain(card.card_name) or "bank card"
    if not card.uploaded_at:
        return f"We don’t have your {name} rides yet."
    return (
        f"We have your {name} rides through {short_day(local_day(card.uploaded_at))}."
    )


def _missing(waiting_on: Sequence[ClipperCard]) -> str:
    started = any(card.uploaded_at for card in waiting_on)
    return "Upload the rest" if started else "Upload them"


def upload(period: str, waiting_on: Sequence[ClipperCard], site: str) -> Content:
    month = month_name(period)
    december = period.endswith("-12")
    rest = f"your {month} and your {period[:4]} recap" if december else f"your {month}"
    text = (
        f"{' '.join(map(_through, waiting_on))} {_missing(waiting_on)} to see {rest}."
    )
    return Content(
        subject=f"Upload your {month} rides",
        preview=text,
        parts=(
            Banner(f"Your {month} is missing rides", "", RED),
            Text(text),
            Button("Upload rides", f"{site}/settings#bank-cards"),
        ),
        why=INSTEAD,
    )


def _top(top: Top) -> str:
    if not top.code:
        return top.system
    # Some agencies' names list half the route.
    name = top.name if top.name != top.code and len(top.name) <= 20 else ""
    return f"{top.system} {top.code} {name}".strip()


def _place(race: Standing) -> str:
    return f"{race.place} of {len(race.rows)}, {plain(race.gap)}"


def _recap_parts(recap: Recap, site: str, waiting: bool) -> list[Part]:
    rows = [("Most ridden", _top(recap.top)), ("Rider sign", recap.kind.sign.title())]
    if recap.systems:
        rows.insert(0, ("Transit systems", str(len(recap.systems))))
    if recap.race and not waiting:
        rows.append(("Race", _place(recap.race)))
    return [
        Banner(_count(recap.rides), f"Your {recap.year}", YELLOW, INK),
        Facts(tuple(rows)),
        Button(f"See your {recap.year} recap", f"{site}/recap/{recap.year}"),
    ]


def month(m: Month, site: str, *, manage: str, first: bool) -> Content:
    name, year = month_name(m.period), m.period[:4]
    what = "Lyft Bike ride" if m.bikes_only else "ride"
    parts: list[Part] = []
    if first:
        parts.append(
            Note("New: a monthly email about your rides.", "Turn it off", manage)
        )
    if m.recap:
        parts += _recap_parts(m.recap, site, bool(m.waiting_on))
    won = bool(m.race and m.race.won)
    if m.rides:
        parts.append(Banner(_count(m.rides, what), f"{name} {year}", RED))
        if m.record:
            parts.append(Text("Your busiest month yet!"))
        elif m.before is not None:
            parts.append(
                Text(_compared(m.rides, m.before, month_name(previous(m.period))))
            )
        rows = []
        if m.race:
            rows.append(("Race", _place(m.race)))
        if m.top:
            rows.append(("Most ridden", _top(m.top)))
        if m.spent:
            rows.append(("Spent", f"${m.spent:,}"))
        if m.bikes:
            rows.append(("Lyft Bike", _count(m.bikes)))
        rows += m.news
        if rows:
            parts.append(Facts(tuple(rows)))
        for card in m.waiting_on:
            parts.append(
                Note(_through(card), _missing([card]), f"{site}/settings#bank-cards")
            )
        parts.append(Button("See your rides", f"{site}/"))

    if m.recap and m.rides:
        subject = f"Your {m.recap.year} recap is here"
        preview = f"{_count(m.recap.rides)} in {m.recap.year}, {m.rides:,} in {name}."
    elif m.recap:
        subject = f"Your {m.recap.year} recap is here"
        preview = f"{_count(m.recap.rides)} in {m.recap.year}."
    else:
        subject = f"Your {name}: {_count(m.rides, what)}"
        if m.record:
            subject = f"{name} was your busiest month yet"
        elif won:
            subject = f"You won {name}’s race!"
        preview = f"{_count(m.rides, what)} in {name}."
    return Content(subject, preview, tuple(parts), MONTHLY)


def _compared(now: int, before: int, name: str) -> str:
    if now == before:
        return f"Same as {name}."
    diff = abs(now - before)
    return f"{diff:,} {'more' if now > before else 'fewer'} than {name}."
