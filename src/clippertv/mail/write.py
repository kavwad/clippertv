"""The words of each email."""

from __future__ import annotations

from collections.abc import Sequence

from clippertv.analytics.recap import Recap, Top
from clippertv.analytics.standings import Standing
from clippertv.data.models import ClipperCard, User
from clippertv.derive.modes import LYFT_BIKE
from clippertv.mail.month import FirstImport, Month, previous
from clippertv.mail.race import RaceNow
from clippertv.mail.render import (
    INK,
    RED,
    YELLOW,
    Banner,
    Bar,
    Bars,
    Button,
    Content,
    Divider,
    Facts,
    Note,
    Part,
    Row,
    Text,
    plain,
)
from clippertv.mail.rules import Ask, local_day
from clippertv.web.templating import month_name, short_day

INVITE = "See who rides transit more each month!"
CLIPPER = "clippercard.com"
CLIPPER_URL = "https://www.clippercard.com/web-login"
MOST_BARS = 5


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
    enter = f"Enter your current {CLIPPER} password"
    if last:
        behind = f"New transit rides stopped coming in on {short_day(local_day(last))}."
        text = f"{behind} {enter} to catch up."
    else:
        text = f"{enter} to see your transit rides."
    return Content(
        subject="ClipperTV can’t sign in to Clipper",
        preview=behind if last else text,
        parts=(
            Banner("Clipper rejected your password"),
            Text(text, CLIPPER, CLIPPER_URL),
            Button("Update password", f"{site}/settings#clipper-account"),
        ),
    )


def import_empty(user: User, site: str) -> Content:
    bank_cards = f"{site}/settings#bank-cards"
    if user.clipper_card_count == 0:
        return Content(
            subject="There’s no card in your Clipper account",
            preview="Register yours to see its rides.",
            parts=(
                Banner("No Clipper card found"),
                Text(
                    f"Register your card on {CLIPPER} and we’ll add its transit"
                    " rides once Clipper sends them.",
                    CLIPPER,
                    CLIPPER_URL,
                ),
                Note(
                    "Do you use a bank card instead?", "Upload those rides", bank_cards
                ),
                Button("Register your card", CLIPPER_URL),
            ),
        )
    return Content(
        subject="We haven’t found any Clipper rides",
        preview="We’ll keep checking.",
        parts=(
            Banner("No rides found"),
            Text(
                "Clipper hasn’t sent us any rides, but we’ll keep checking. Make sure"
                f" the card you use is registered on {CLIPPER}.",
                CLIPPER,
                CLIPPER_URL,
            ),
            Text("Do you use a bank card instead? Upload those rides in Settings."),
            Button("Upload bank card rides", bank_cards),
        ),
    )


def _long_month(period: str) -> str:
    return f"{month_name(period)} {period[:4]}"


def import_done(found: FirstImport, site: str) -> Content:
    rides, since = _count(found.rides), _long_month(found.first)
    rows: list[Row] = []
    if found.systems > 1:
        rows.append(("Transit systems", str(found.systems)))
    if found.top:
        rows.append(("Most ridden", _top(found.top)))
    if found.busiest:
        month, most = found.busiest
        rows.append(("Busiest month", f"{_long_month(month)}, {_count(most)}"))
    if found.streak:
        rows.append(("Longest streak", f"{found.streak} days"))
    return Content(
        subject="Your transit rides are in",
        preview=f"{rides} since {since}.",
        parts=(
            Banner(rides, f"Since {since}", RED, bay=True),
            *([Facts(tuple(rows))] if rows else []),
            Text("We’ll update your counts every morning!"),
            Button("See your rides", f"{site}/"),
        ),
    )


def _so_far(now: RaceNow) -> str:
    return f"{'so far ' if now.live else ''}in {month_name(now.period)}"


def race(asks: Sequence[Ask], now: RaceNow | None, site: str) -> Content:
    names = [plain(a.name) or "A friend" for a in asks]
    who = _names(names)
    want = "wants" if len(names) == 1 else "want"
    dare = []
    if now and now.mine:
        rival = who if len(names) == 1 else "they"
        mine = _count(now.mine, "transit ride")
        dare = [Text(f"Can {rival} beat your {mine} {_so_far(now)}?")]
    return Content(
        subject=f"{who} {want} to race you",
        preview=INVITE,
        parts=(
            Banner(f"{who} {want} to race", "", YELLOW, INK),
            *dare,
            Text(
                "If you accept, they’ll see your name and"
                f" {'' if dare else 'transit '}ride totals."
            ),
            Button("See request" if len(names) == 1 else "See requests", f"{site}/"),
        ),
    )


def _bars(now: RaceNow | None, new: Sequence[Ask]) -> list[Part]:
    """The standings, if whoever just joined is in them."""
    if not (now and now.standing):
        return []
    joined = {now.names[a.asker_id] for a in new if a.asker_id in now.names}
    if not joined:
        return []
    rows = now.standing.rows
    # The front of the race, but always the rider and whoever is new.
    must = [r for r in rows if r.me or r.name in joined]
    others = [r for r in rows if r not in must]
    keep = [*must, *others[: max(0, MOST_BARS - len(must))]]
    return [
        Bars(
            f"Rides {_so_far(now)}",
            tuple(
                Bar(
                    r.place,
                    plain(r.name) or "A friend",
                    r.rides,
                    r.share,
                    r.color,
                    r.me,
                )
                for r in rows
                if r in keep
            ),
        )
    ]


def joined(asks: Sequence[Ask], now: RaceNow | None, site: str) -> Content:
    who = _names([plain(a.name) or "a friend" for a in asks])
    return Content(
        subject=f"You’re racing {who} now",
        preview=INVITE,
        parts=(
            Banner(f"You’re racing {who}", "", YELLOW, INK),
            *_bars(now, asks),
            Text("You can see each other’s transit ride totals in ClipperTV."),
            Note(
                "Not someone you know?",
                "Remove them in Settings",
                f"{site}/settings#friends",
            ),
            Button("See standings", f"{site}/"),
        ),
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
        subject=f"Upload your {month} transit rides",
        preview=text,
        parts=(
            Banner(f"Your {month} is missing rides"),
            Text(text),
            Button("Upload rides", f"{site}/settings#bank-cards"),
        ),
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
    rows: list[Row] = [("Most ridden", _top(recap.top))]
    if recap.systems:
        rows.insert(0, ("Transit systems", str(len(recap.systems))))
    if recap.race and not waiting:
        rows.append(("Race", _place(recap.race)))
    sign = recap.kind
    rows.append(("Rider sign", sign.sign.title(), f"{sign.headline}. {sign.detail}"))
    return [
        Banner(_count(recap.rides), f"Your {recap.year}", YELLOW, INK, bay=True),
        Facts(tuple(rows)),
        Button(f"See your {recap.year} recap", f"{site}/recap/{recap.year}"),
    ]


def month(m: Month, site: str) -> Content:
    name, year = month_name(m.period), m.period[:4]
    what = "Lyft Bike ride" if m.bikes_only else "ride"
    parts: list[Part] = []
    if m.recap:
        parts += _recap_parts(m.recap, site, bool(m.waiting_on))
    if m.recap and m.rides:
        parts.append(Divider())
    if m.rides:
        # One skyline an email: the year's block has it in January.
        label = f"{name} {year}"
        parts.append(Banner(_count(m.rides, what), label, RED, bay=not m.recap))
        if m.record:
            parts.append(Text("Your busiest month yet."))
        elif m.before is not None:
            parts.append(
                Text(_compared(m.rides, m.before, month_name(previous(m.period))))
            )
        rows: list[Row] = []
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

    total = _count(m.rides, "Lyft Bike ride" if m.bikes_only else "transit ride")
    if m.recap:
        subject = f"Your {m.recap.year} recap is here!"
        bikes = LYFT_BIKE in m.recap.by_system
        year_total = _count(
            m.recap.rides, "Lyft Bike ride" if bikes else "transit ride"
        )
        preview = f"{year_total} in {m.recap.year}"
        preview += f", {m.rides:,} in {name}." if m.rides else "."
    elif m.record:
        subject, preview = f"{name} was your busiest month yet!", f"{total}."
    elif m.race and m.race.won:
        subject = f"You won {name}’s race!"
        preview = f"{total}, {plain(m.race.gap)}."
    else:
        subject, preview = f"Your {name}: {total}", "See your month."
        if m.before is not None:
            preview = _compared(m.rides, m.before, month_name(previous(m.period)))
        elif m.top:
            preview = f"Most ridden: {_top(m.top)}."
    return Content(subject, preview, tuple(parts))


def _compared(now: int, before: int, name: str) -> str:
    if now == before:
        return f"Same as {name}."
    diff = abs(now - before)
    return f"{diff:,} {'more' if now > before else 'fewer'} than {name}."
