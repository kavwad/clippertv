"""Nobody is spammed and nobody is forgotten: made-up riders, day by day."""

import re
from datetime import date, timedelta

import pytest

from clippertv.mail.send import Refused, Stopped, TryLater
from clippertv.mail.store import set_switch
from tests.mail.replay import Replay, per_day, utc
from tests.scenarios import SCENARIOS, Scenario, World

DEC_27, JAN_3 = date(2026, 12, 27), date(2027, 1, 3)
MAR_31 = date(2027, 3, 31)


@pytest.fixture
def w() -> World:
    return World(DEC_27)


def _settled(w: World, name: str = "Robin", **rider):
    """Someone whose first import is long over."""
    user = w.rider(name, **rider)
    w.conn.execute(
        "UPDATE users SET import_done_at = NULL, news_from = '2026-01-01 13:00:00'"
    )
    w.rides(user, date(2025, 1, 3), date(2026, 12, 26), 3)
    return user


# --- Everyone in the bank of scenarios ---


@pytest.mark.parametrize("which", SCENARIOS, ids=lambda s: s.name)
def test_every_scenario_for_two_months(which: Scenario) -> None:
    w = World(which.today)
    user = which.seed(w)
    r = Replay(w)
    r.days(which.today, which.today + timedelta(days=62))
    assert per_day(r.inbox) <= 1
    for rider in {m.message.to for m in r.inbox}:
        mine = [m for m in r.inbox if m.message.to == rider]
        kinds = [m.kind for m in mine]
        # They stopped riding when the scenario ends: a month, a recap, or both.
        assert kinds.count("month") <= 2
        assert kinds.count("upload") <= 1
        assert kinds.count("password") <= 1
        assert kinds.count("import-done") <= 1
        assert len(mine) <= 4
    for mail in r.inbox:
        said = f"{mail.message.subject}\n{mail.message.text}"
        for bad in ("None", "nan", "$0", " 0 ", "station", "Embarcadero", "Fruitvale"):
            assert bad not in said, said
        # An inbox shows the two side by side.
        preview = re.search(r"display:none.*?>(.*?)&#847;", mail.message.html)
        assert preview and f"{mail.message.subject}{preview[1]}".count("!") <= 1
        assert said.count("!") <= 1, said
        assert "/email/" in mail.message.unsubscribe
    if which.name == "nobody-yet":
        assert not r.to(user)


def test_a_steady_rider_gets_one_email_a_month(w: World) -> None:
    user = _settled(w)
    w.rides(user, DEC_27, MAR_31, 3)
    r = Replay(w)
    r.days(DEC_27, date(2027, 4, 10))
    assert r.got(user) == [(f"{m} 3", "month") for m in ("Jan", "Feb", "Mar", "Apr")]
    january, february = (m.message for m in r.to(user)[:2])
    assert "transit rides in 2026" in january.html
    assert "transit rides" in february.subject


# --- The month ---


def test_the_month_waits_for_clipper_then_gives_up(w: World) -> None:
    late, never = _settled(w, "Late"), _settled(w, "Never")
    r = Replay(w)
    r.down = {late.id, never.id}
    r.days(date(2026, 12, 30), date(2027, 1, 20), {date(2027, 1, 4): r.down.clear})
    r.down = {never.id}
    assert r.got(late) == [("Jan 5", "month")]

    w2 = World(DEC_27)
    never = _settled(w2, "Never")
    r = Replay(w2)
    r.down = {never.id}
    r.days(date(2026, 12, 30), date(2027, 1, 20), {date(2027, 1, 10): r.down.clear})
    assert r.got(never) == []


def test_stopping_is_left_in_peace(w: World) -> None:
    user = w.rider()
    w.conn.execute("UPDATE users SET import_done_at = NULL")
    w.rides(user, date(2025, 1, 1), date(2026, 8, 20), 3)
    r = Replay(w)
    r.days(DEC_27, MAR_31)
    # The year's recap, and nothing for months without rides.
    [mail] = r.to(user)
    assert mail.kind == "month" and mail.message.subject == "Your 2026 recap is here!"
    assert "77 rides" in mail.message.text.lower()
    assert "Rider sign: Local. You know your line." in mail.message.text
    assert "* * *" not in mail.message.text  # no month under the year


def _bank_only(w: World, uploaded: date):
    user = w.store.create_user("robin@example.com")
    days = [date(2026, 6, 1) + timedelta(days=n) for n in range(0, 230, 4)]
    w.bank(user, uploaded, *(d for d in days if d < uploaded))
    return user


def test_a_bank_card_is_asked_for_once(w: World) -> None:
    user = _bank_only(w, date(2026, 12, 20))
    r = Replay(w)
    r.days(DEC_27, MAR_31)
    assert r.got(user) == [("Jan 3", "upload")]


def test_uploading_brings_the_month(w: World) -> None:
    user = _bank_only(w, date(2026, 12, 20))
    [card] = w.store.get_user_clipper_cards(user.id)
    r = Replay(w)

    def upload() -> None:
        w.store.mark_uploaded(card.id, utc(date(2027, 1, 4), 12))

    r.days(DEC_27, MAR_31, {date(2027, 1, 4): upload})
    assert r.got(user) == [("Jan 3", "upload"), ("Jan 5", "month"), ("Feb 3", "upload")]


def test_an_incomplete_month_says_so_and_claims_nothing(w: World) -> None:
    user, maya = _settled(w), _settled(w, "Maya")
    w.race(user, maya)
    w.bank(user, date(2026, 12, 10), date(2026, 12, 2))
    r = Replay(w)
    r.days(JAN_3, JAN_3)
    text = r.to(user)[0].message.text
    assert "We have your Visa rides through Dec 10." in text
    assert "than November" not in text and "Race" not in text
    assert "Race" in r.to(maya)[0].message.text  # with what Robin has so far


def test_disconnecting_partway_through_a_month_ends_it(w: World) -> None:
    user = _settled(w, fetched=date(2026, 12, 15))
    w.store.disconnect_clipper(user.id)
    r = Replay(w)
    r.days(DEC_27, MAR_31)
    assert r.got(user) == []


def test_a_new_rider_isnt_sent_the_month_straight_after_their_import(w: World) -> None:
    early = w.rider("Early", fetched=date(2027, 1, 2))
    late = w.rider("Late", fetched=date(2027, 1, 5))
    for user in (early, late):
        w.rides(user, date(2026, 1, 3), date(2026, 12, 26), 3)
    r = Replay(w)
    r.days(date(2027, 1, 6), date(2027, 1, 20))
    assert r.got(early) == [("Jan 6", "month")]
    assert r.got(late) == [("Jan 6", "import-done")]


def test_the_month_isnt_crowded_out(w: World) -> None:
    """Someone new asks every day: the month still gets its day."""
    user = _settled(w)
    r = Replay(w)

    def ask(n: int):
        return lambda: r.ask(w.rider(f"Pal{n}"), user, utc(date(2027, 1, n), 12))

    r.days(
        date(2027, 1, 1),
        date(2027, 1, 12),
        {date(2027, 1, n): ask(n) for n in range(1, 11)},
    )
    got = r.got(user)
    assert ("Jan 6", "month") in got
    assert per_day(r.inbox) == 1


# --- Race requests ---


def test_asking_again_and_again_is_one_email(w: World) -> None:
    user, pest = _settled(w), w.rider("Pest", imported=False)
    r = Replay(w)

    def ask(day: date):
        return lambda: r.ask(pest, user, utc(day, 12))

    def decline() -> None:
        [asked] = w.store.get_incoming_invites(user)
        w.store.remove_share(user, asked.share.id)

    days = [date(2027, 1, 10) + timedelta(days=n) for n in range(12)]
    r.days(
        days[0],
        days[-1],
        {day: (decline if n % 2 else ask(day)) for n, day in enumerate(days)},
    )
    assert r.got(user) == [("Jan 11", "race")]


def test_requests_on_one_day_come_together_and_answered_ones_dont(w: World) -> None:
    user = _settled(w)
    maya, theo, ann = (w.rider(n, imported=False) for n in ("Maya", "Theo", "Ann"))
    r = Replay(w)
    for friend in (maya, theo, ann):
        r.ask(friend, user, utc(DEC_27, 7))
    declined = next(
        v for v in w.store.get_incoming_invites(user) if v.other_label == "Ann"
    )
    w.store.remove_share(user, declined.share.id)
    r.emails(utc(DEC_27, 8))
    [mail] = r.to(user)
    assert mail.message.subject == "Maya and Theo want to race you"
    assert "@" not in mail.message.text  # nobody's address


def test_a_request_dares_you_with_your_own_month(w: World) -> None:
    user = _settled(w)
    w.conn.execute("DELETE FROM raw_csv WHERE start_datetime LIKE '2026-12%'")
    w.rides(user, date(2026, 12, 1), date(2026, 12, 20), 2)  # ten of them
    r = Replay(w)
    r.ask(w.rider("Maya", imported=False), user, utc(DEC_27, 7))
    r.emails(utc(DEC_27, 8))
    [mail] = r.to(user)
    dare = "Can Maya beat your 10 transit rides so far in December?"
    assert dare in mail.message.text


def test_a_request_to_someone_whose_rides_are_behind_gives_no_number(w: World) -> None:
    user = _settled(w)
    w.conn.execute("UPDATE users SET last_fetched_at = '2026-12-10 13:00:00'")
    r = Replay(w)
    r.ask(w.rider("Maya", imported=False), user, utc(DEC_27, 7))
    r.emails(utc(DEC_27, 8))
    [mail] = r.to(user)
    assert "Can Maya" not in mail.message.text
    assert "they’ll see your name and transit ride totals" in mail.message.text


def test_an_old_request_isnt_dug_up(w: World) -> None:
    user = _settled(w)
    r = Replay(w)
    r.ask(w.rider("Maya", imported=False), user, utc(date(2026, 12, 10), 8))
    r.emails(utc(DEC_27, 8))
    assert r.inbox == []


def test_a_name_cant_carry_a_link(w: World) -> None:
    user = _settled(w)
    r = Replay(w)
    crook = w.rider("Win at https://evil.example/x <b>now</b>", imported=False)
    r.ask(crook, user, utc(DEC_27, 7))
    r.emails(utc(DEC_27, 8))
    [mail] = r.to(user)
    for said in (mail.message.subject, mail.message.text, mail.message.html):
        assert "evil.example" not in said and "<b>" not in said


def test_a_pick_from_people_you_may_know_never_shows_an_email(w: World) -> None:
    user = _settled(w)
    picker = w.store.create_user("secret.person@example.com")
    w.store.invite_to_compare(picker, user.email, via_handle="robin", kind="pick")
    r = Replay(w)
    r.ask(picker, user, utc(DEC_27, 7))
    r.emails(utc(DEC_27, 8))
    [mail] = r.to(user)
    assert "secret" not in f"{mail.message.subject} {mail.message.html}".lower()


def _join(w: World, rider, *names: str) -> list:
    """Friends who open the rider's race link on DEC_27."""
    friends = [w.rider(name, imported=False) for name in names]
    for friend in friends:
        assert w.store.join_race(friend, rider)
    w.conn.execute(
        "UPDATE comparison_shares SET accepted_at = ? WHERE kind = 'link'",
        [str(utc(DEC_27, 7))],
    )
    return friends


def test_joining_by_link_is_one_email_for_a_days_friends(w: World) -> None:
    user = _settled(w)
    maya, _theo = _join(w, user, "Maya", "Theo")
    r = Replay(w)
    r.days(DEC_27, date(2026, 12, 28))
    assert {m.kind for m in r.inbox} <= {"joined", "import-empty"}
    [mail] = [m for m in r.inbox if m.kind == "joined"]
    assert mail.message.to == user.email and mail.kind == "joined"
    assert mail.message.subject == "You’re racing Maya and Theo now"
    assert "@" not in mail.message.text
    # Leaving and coming back isn't news.
    [share] = [v for v in w.store.get_sharing(user).links if v.other_id == maya.id]
    w.store.remove_share(user, share.share.id)
    w.store.join_race(maya, user)
    r.emails(utc(date(2026, 12, 29), 8))
    assert [kind for _, kind in r.got(user)] == ["joined"]


def test_joining_shows_the_standings_once_the_friend_has_rides(w: World) -> None:
    user = _settled(w)
    maya, crowd = w.rider("Maya"), [w.rider(f"Pal{n}") for n in range(6)]
    w.rides(maya, date(2026, 12, 1), date(2026, 12, 26), 13)  # two: last of all
    for pal in crowd:
        w.rides(pal, date(2026, 12, 1), date(2026, 12, 26), 1)
    w.race(user, *crowd)
    w.conn.execute("UPDATE users SET import_done_at = NULL")
    assert w.store.join_race(maya, user)
    w.conn.execute(
        "UPDATE comparison_shares SET accepted_at = ? WHERE kind = 'link'",
        [str(utc(DEC_27, 7))],
    )
    r = Replay(w)
    r.emails(utc(DEC_27, 8))
    [mail] = r.to(user)
    _, _, bars = mail.message.text.partition("Rides so far in December\n")
    lanes = bars.partition("\n\n")[0].split("\n")
    names = [lane.partition(":")[0].split(" ")[1] for lane in lanes]
    # The front of the race, and always the two it's about.
    assert len(names) == 5 and names[0].startswith("Pal") and "Robin" in names
    assert lanes[-1] == "8th Maya: 2"


def test_joining_without_rides_yet_shows_no_standings(w: World) -> None:
    user = _settled(w)
    w.race(user, _settled(w, "Theo"))
    _join(w, user, "Maya")
    r = Replay(w)
    r.emails(utc(DEC_27, 8))
    [mail] = r.to(user)
    assert mail.message.subject == "You’re racing Maya now"
    assert "Rides so far" not in mail.message.text


def test_a_joined_race_they_have_seen_isnt_emailed(w: World) -> None:
    user = _settled(w)
    _join(w, user, "Maya")
    w.store.mark_told(user, [v.share.id for v in w.store.get_sharing(user).links])
    r = Replay(w)
    r.emails(utc(DEC_27, 8))
    assert r.inbox == []


def test_a_friend_who_joins_with_no_name_keeps_their_email_private(w: World) -> None:
    user = _settled(w)
    w.store.join_race(w.store.create_user("secret.person@example.com"), user)
    w.conn.execute("UPDATE comparison_shares SET accepted_at = '2026-12-27 12:00:00'")
    r = Replay(w)
    r.emails(utc(DEC_27, 8))
    [mail] = r.to(user)
    assert "secret" not in f"{mail.message.subject} {mail.message.html}".lower()


# --- Clipper trouble ---


def test_a_wrong_password_is_one_email_however_long(w: World) -> None:
    user = _settled(w)
    r = Replay(w)
    r.refused = {user.id}
    r.days(date(2027, 1, 10), date(2027, 4, 20))
    assert r.got(user) == [("Jan 12", "password")]


def test_a_second_wrong_password_is_news(w: World) -> None:
    user = _settled(w)
    r = Replay(w)
    r.refused = {user.id}

    def fix() -> None:
        r.refused.clear()
        w.store.set_clipper_credentials(user.id, "c@example.com", "new")

    def break_again() -> None:
        r.refused.add(user.id)

    events = {date(2027, 1, 14): fix, date(2027, 1, 17): break_again}
    r.days(date(2027, 1, 10), date(2027, 1, 31), events)
    assert r.got(user) == [("Jan 12", "password"), ("Jan 20", "password")]


def test_a_flaky_login_isnt_a_weekly_email(w: World) -> None:
    """Clipper turns the same password away for three days, then lets it in."""
    user = _settled(w)
    r = Replay(w)
    first = date(2027, 1, 8)
    events = {}
    for week in range(3):
        start = first + timedelta(days=7 * week)
        events[start] = lambda: r.refused.add(user.id)
        events[start + timedelta(days=4)] = r.refused.clear
    r.days(date(2027, 1, 8), date(2027, 1, 24), events)
    assert [kind for _, kind in r.got(user)] == ["password"]


def test_a_clipper_outage_is_no_email(w: World) -> None:
    user = _settled(w)
    r = Replay(w)
    r.down = {user.id}
    r.days(date(2027, 1, 10), date(2027, 1, 25))
    assert r.got(user) == []


# --- First imports ---


def test_a_first_import_that_fails_once_isnt_mentioned(w: World) -> None:
    user = w.rider(imported=False)
    w.rides(user, date(2026, 1, 3), date(2026, 12, 26), 3)
    w.store.record_fetch_failure(user.id, flag_reauth_at=None)
    r = Replay(w)
    r.days(date(2027, 1, 10), date(2027, 1, 20))
    assert r.got(user) == [("Jan 10", "import-done")]


def test_a_first_import_that_keeps_failing_is_no_email_until_it_works(
    w: World,
) -> None:
    user = w.rider(imported=False)
    w.rides(user, date(2026, 1, 3), date(2026, 12, 26), 3)
    r = Replay(w)
    r.down = {user.id}
    r.days(date(2027, 1, 10), date(2027, 1, 30), {date(2027, 1, 18): r.down.clear})
    assert r.got(user) == [("Jan 19", "import-done")]


def test_a_first_import_says_what_it_found(w: World) -> None:
    user = w.rider()
    for day in range(3, 9):
        w.ride(user, date(2026, 11, day))
    w.ride(user, date(2026, 12, 2), "BART", "Fruitvale", end="Embarcadero (BART)")
    r = Replay(w)
    r.emails(utc(DEC_27, 8))
    [mail] = r.to(user)
    for fact in (
        "7 RIDES",
        "Transit systems: 2",
        "Most ridden: Muni 7",
        "Busiest month: November 2026, 6 rides",
        "Longest streak: 6 days",
    ):
        assert fact in mail.message.text
    assert "Fruitvale" not in mail.message.text


def test_whoever_saw_their_rides_come_in_isnt_told(w: World) -> None:
    user = w.rider()
    w.rides(user, date(2026, 1, 3), date(2026, 12, 26), 3)
    w.store.mark_import_seen(user.id, utc(DEC_27, 6))
    r = Replay(w)
    r.days(DEC_27, date(2026, 12, 31))
    assert r.got(user) == []


def test_only_a_first_import_counts_as_one(w: World) -> None:
    user = _settled(w)
    w.store.record_fetch_success(user.id, utc(DEC_27, 6))
    assert w.store.get_user_by_id(user.id).import_done_at is None
    # A different Clipper account starts over.
    w.store.forget_last_fetch(user.id)
    w.store.record_fetch_success(user.id, utc(DEC_27, 7))
    assert w.store.get_user_by_id(user.id).import_done_at == utc(DEC_27, 7)


def test_no_rides_waits_a_day_for_clipper_to_find_some(w: World) -> None:
    """Clipper can answer with nothing, then have the whole history hours later."""
    late, never, sure = w.rider("Late"), w.rider("Never"), w.rider("Sure")
    w.bank(sure, date(2026, 12, 20), date(2026, 12, 4))
    r = Replay(w)
    r.emails(utc(DEC_27, 9))
    assert r.inbox == []
    w.rides(late, date(2026, 1, 3), date(2026, 12, 26), 3)
    r.rebuild(utc(DEC_27, 12))
    r.days(date(2026, 12, 28), date(2027, 1, 20))
    assert r.got(late) == [("Dec 28", "import-done"), ("Jan 3", "month")]
    assert r.got(never) == [("Dec 28", "import-empty")]
    assert [kind for _, kind in r.got(sure)] == ["month"]  # from their bank card


def test_no_card_at_clipper_is_told_to_register_one(w: World) -> None:
    """Some riders have a clippercard.com login and never added their card."""
    bare, listed = w.rider("Bea"), w.rider("Lee")
    w.store.sync_listed_cards(bare.id, [])
    w.conn.execute("UPDATE users SET clipper_card_count = 1 WHERE id = ?", [listed.id])
    r = Replay(w)
    r.days(DEC_27, date(2026, 12, 28))
    [mail], [other] = r.to(bare), r.to(listed)
    assert mail.message.subject == "There’s no card in your Clipper account"
    assert "Register your card on clippercard.com" in mail.message.text
    assert other.message.subject == "We haven’t found any Clipper rides"


def test_rides_after_no_rides_are_news(w: World) -> None:
    user = w.rider()
    r = Replay(w)

    def arrive() -> None:
        w.rides(user, date(2026, 1, 3), date(2026, 12, 26), 3)

    r.days(DEC_27, date(2027, 1, 20), {date(2027, 1, 9): arrive})
    assert r.got(user) == [("Dec 28", "import-empty"), ("Jan 10", "import-done")]


# --- Switches, accounts that go, and sending that fails ---


def test_switched_off_is_off(w: World) -> None:
    user = _settled(w)
    r = Replay(w)
    r.ask(w.rider("Maya", imported=False), user, utc(DEC_27, 7))
    for switch in ("month", "race", "account"):
        set_switch(r.db, user.id, switch, False)
    r.refused = {user.id}
    r.days(DEC_27, date(2027, 2, 10))
    assert r.got(user) == []


def test_a_deleted_account_leaves_nothing_behind(w: World) -> None:
    user, maya = _settled(w), w.rider("Maya", imported=False)
    r = Replay(w)
    r.ask(maya, user, utc(DEC_27, 7))
    r.emails(utc(DEC_27, 8))
    count = "SELECT (SELECT COUNT(*) FROM email_log), COUNT(*) FROM email_settings"
    assert w.conn.execute(count).fetchone() == (1, 1)
    w.store.delete_user(maya)
    assert w.conn.execute(count).fetchone() == (0, 1)
    w.store.delete_user(user)
    assert w.conn.execute(count).fetchone() == (0, 0)


def test_an_hour_long_outage_is_made_up_for(w: World) -> None:
    user = _settled(w)
    r = Replay(w)
    r.fetch(JAN_3)
    r.outage = TryLater("503")
    r.emails(utc(JAN_3, 8))
    r.outage = None
    r.emails(utc(JAN_3, 9))
    r.emails(utc(JAN_3, 9, 5))
    assert r.got(user) == [("Jan 3", "month")]


def test_a_crash_after_sending_doesnt_send_twice(w: World) -> None:
    user = _settled(w)
    r = Replay(w)
    r.fetch(JAN_3)
    r.lost = KeyboardInterrupt()
    with pytest.raises(KeyboardInterrupt):
        r.emails(utc(JAN_3, 8))
    r.lost = None
    r.emails(utc(JAN_3, 8, 5))  # still counts as being sent
    r.days(date(2027, 1, 4) + timedelta(days=1), date(2027, 1, 20))
    assert r.got(user) == [("Jan 3", "month")]


def test_an_address_that_bounces_isnt_retried(w: World) -> None:
    _settled(w)
    r = Replay(w)
    r.outage = Refused("422")
    r.days(JAN_3, JAN_3)
    tries = w.conn.execute("SELECT status, attempts FROM email_log").fetchall()
    assert tries == [("refused", 1)]


def test_a_bad_key_stops_the_run_and_costs_nobody_a_try(w: World) -> None:
    user = _settled(w)
    r = Replay(w)
    r.fetch(JAN_3)
    r.outage = Stopped("401")
    for minute in range(8):
        with pytest.raises(Stopped):
            r.emails(utc(JAN_3, 8, minute))
    r.outage = None
    r.emails(utc(JAN_3, 9))
    assert r.got(user) == [("Jan 3", "month")]


def test_the_days_limit_spends_itself_on_what_cant_wait(w: World) -> None:
    riders = [_settled(w, f"Rider{n}") for n in range(4)]
    w.store.set_needs_reauth(riders[3].id, True)
    r = Replay(w)
    r.refused = {riders[3].id}
    for n in range(3, 8):
        r.fetch(date(2027, 1, n))
        r.emails(utc(date(2027, 1, n), 8), limit=2)
    kinds = [(m.day.day, m.kind) for m in r.inbox]
    assert kinds[0] == (3, "password")
    assert all(len(r.to(u)) == 1 for u in riders)


def test_one_riders_bad_data_doesnt_cost_the_others(w: World) -> None:
    broken, fine = _settled(w, "Broken"), _settled(w, "Fine")
    r = Replay(w)
    r.fetch(JAN_3)
    w.conn.execute(
        "UPDATE boardings SET ts = 'soon' WHERE account_number = ?",
        [f"card-{broken.id}"],
    )
    report = r.emails(utc(JAN_3, 8))
    assert r.got(fine) == [("Jan 3", "month")]
    assert report.failed == {"compose": 1}


def test_a_dry_run_stores_nothing(w: World) -> None:
    from clippertv.mail.run import run_emails

    user = _settled(w)
    r = Replay(w)
    r.fetch(JAN_3)
    report = run_emails(r.db, w.store, r.ql, None, utc(JAN_3, 8))
    assert report.to == [(user.id, "month")]
    assert w.conn.execute("SELECT COUNT(*) FROM email_log").fetchone() == (0,)
    assert w.conn.execute("SELECT COUNT(*) FROM email_settings").fetchone() == (0,)


def test_an_email_never_says_where_or_when(w: World) -> None:
    user = _settled(w)
    bart = {"op": "BART", "start": "Fruitvale", "end": "Embarcadero (BART)"}
    w.rides(user, date(2026, 1, 1), date(2026, 12, 26), 1, fare=4.4, **bart)
    r = Replay(w)
    r.days(JAN_3, JAN_3)
    [mail] = r.to(user)
    for place in ("Fruitvale", "Embarcadero", "am", "pm"):
        assert f" {place}" not in mail.message.text


def test_samples_send_one_of_each_and_change_nothing(w: World) -> None:
    from clippertv.mail.run import find_user, send_samples

    user, _maya = _settled(w), _settled(w, "Maya")
    w.bank(user, date(2026, 12, 20), date(2026, 12, 4))
    r = Replay(w)
    r._now = utc(DEC_27, 12)
    assert find_user(w.store, "rob") == user.id
    report = send_samples(r.db, w.store, r.ql, r, r._now, user.id)
    assert set(report.sent) == {
        "month",
        "race",
        "joined",
        "password",
        "import-done",
        "import-empty",
        "upload",
    }
    assert {m.message.to for m in r.inbox} == {user.email}
    assert "Your 2026 recap is here!" in {m.message.subject for m in r.inbox}
    r.fetch(JAN_3)
    r.inbox.clear()
    r.emails(utc(JAN_3, 8))
    assert [kind for _, kind in r.got(user)] == ["month"]
