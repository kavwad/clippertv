"""Race links that start the race, and picking from friends' friends."""

import pytest

from clippertv.data.models import User
from clippertv.data.user_store import UserStore
from tests.web.test_next_steps import _page, _words
from tests.web.test_race_links import _client, store  # noqa: F401


def _rider(store: UserStore, name: str, shown: bool | None = None) -> User:  # noqa: F811
    """Their email's name differs from their own, to catch it leaking."""
    user = store.create_user(f"{name.lower()}.private@example.com")
    store.set_first_name(user, f"{name} Lastname")
    if shown is not None:
        store.set_name_shown(user.id, shown)
    return _now(store, user)


def _now(store: UserStore, user: User) -> User:  # noqa: F811
    found = store.get_user_by_id(user.id)
    assert found is not None
    return found


def _friends(store: UserStore, user: User) -> list[str]:  # noqa: F811
    return sorted(v.other_label for v in store.get_links(user))


def _known(store: UserStore, user: User) -> dict[str, str]:  # noqa: F811
    return {p.name: p.state for p in store.get_people(_now(store, user)).known}


@pytest.fixture
def circle(store):  # noqa: F811
    """Priya races Maya, Theo and Hana, who don't race each other."""
    priya = _rider(store, "Priya", True)
    others = [_rider(store, n, s) for n, s in (("Maya", True), ("Theo", True))]
    others.append(_rider(store, "Hana"))
    for other in others:
        assert store.join_race(other, priya)
    return priya, *others


# --- The link ---


def test_a_link_with_its_code_starts_the_race(store):  # noqa: F811
    priya = _rider(store, "Priya")
    link = f"/race/{priya.handle}/{priya.race_code}"
    page = _client().get(link).text
    assert f'/login?race=priya/{priya.race_code}"' in page
    bob = _client("bob.private@example.com")
    back = bob.get("/login", params={"race": f"priya/{priya.race_code}"})
    assert back.headers["location"] == link

    assert "once they accept" not in bob.get(link).text
    assert not store.get_links(priya)  # opening it starts nothing
    assert bob.post(link, data={"name": "Bob"}).headers["location"] == link
    assert "You're racing Priya!" in bob.get(link).text
    assert _friends(store, priya) == ["Bob"]

    # She's told, once, and neither learns the other's email.
    owner = _client(priya.email)
    store.create_bank_card(priya.id, "Visa")
    page = owner.get("/")
    assert "used your race link" in page.text or "From your race link" in page.text
    for html in (page.text, owner.get("/settings").text):
        assert "bob.private" not in html
    assert "priya.private" not in bob.get("/settings").text
    [ask] = _page(owner).select("#banners input[name=ids]")
    # Not for him to dismiss, nor told himself: he knows.
    bob.post("/race-started/seen", data={"ids": ask["value"]})
    assert "You're racing" in _words(_page(owner).select_one("#banners"))
    assert "You're racing" not in bob.get("/").text
    owner.post("/race-started/seen", data={"ids": ask["value"]})
    assert "You're racing" not in _words(_page(owner).select_one("#banners"))


def test_a_guessed_link_still_asks_and_never_gives_the_code(store):  # noqa: F811
    priya = _rider(store, "Priya")
    code = priya.race_code
    bob = _client("bob@example.com")
    for path in ("/race/priya", "/race/priya/0000000000"):
        assert code not in _client().get(path).text
        assert code not in bob.get(path).text
        bob.post(path, data={"name": "Bob"})
        assert not store.get_links(priya)
        assert code not in bob.get(path).text
    [ask] = store.get_incoming_invites(priya)
    assert ask.other_email == "bob@example.com"
    # With the real one, the wait is over.
    assert "Race Priya</button>" in bob.get(f"/race/priya/{code}").text
    bob.post(f"/race/priya/{code}")
    assert _friends(store, priya) == ["Bob"]
    assert not store.get_incoming_invites(priya)
    assert not store.join_race(store.get_user_by_email("bob@example.com"), priya)


def test_a_new_name_or_turning_it_off_ends_the_old_link(store):  # noqa: F811
    priya = _rider(store, "Priya")
    store.set_handle(priya.id, "priya")  # saved again unchanged: the same link
    assert _now(store, priya).race_code == priya.race_code
    store.set_handle(priya.id, "")
    assert _now(store, priya).race_code is None
    store.set_handle(priya.id, "priya")
    _client("bob@example.com").post(f"/race/priya/{priya.race_code}")
    assert not store.get_links(priya)


def test_joining_someone_who_had_asked_you(store):  # noqa: F811
    priya, bob = _rider(store, "Priya"), _rider(store, "Bob")
    store.invite_to_compare(priya, bob.email, via_handle=bob.handle)
    assert store.join_race(bob, priya)
    assert len(_friends(store, bob)) == 1
    assert not store.get_outgoing_invites(priya)


# --- Friends' friends ---


def test_only_those_who_show_their_name_are_named(store, circle):  # noqa: F811
    _, maya, _, hana = circle
    people = store.get_people(maya)
    assert [(p.name, p.friend) for p in people.known] == [("Theo", "Priya")]
    assert (people.total, people.unnamed) == (2, 1)
    # Hana hasn't agreed to show hers, so she sees nobody's; only how many.
    people = store.get_people(hana)
    assert (people.known, people.total) == ([], 2)
    assert store.get_people(circle[0]).total == 0  # they're all her friends


def test_strangers_are_never_listed(store, circle):  # noqa: F811
    zoe = _rider(store, "Zoe", True)
    assert "Zoe" not in _known(store, circle[1])
    assert store.get_people(zoe).total == 0
    # Three steps away is too far.
    store.join_race(zoe, circle[2])
    assert "Zoe" not in _known(store, circle[1])
    assert "Zoe" in _known(store, circle[0])
    client = _client(circle[1].email)
    client.post(f"/people/{zoe.id}/pick")
    client.post("/people/nobody/pick")
    client.post(f"/people/{circle[3].id}/pick")  # Hana doesn't show her name
    assert not store.get_outgoing_invites(circle[1])


def test_two_people_race_once_they_pick_each_other(store, circle):  # noqa: F811
    _, maya, theo, _ = circle
    client = _client(maya.email)
    html = client.post(f"/people/{theo.id}/pick").text
    assert "Asked Theo. Undo" in html
    assert _friends(store, maya) == ["Priya"]
    assert _known(store, theo) == {"Maya": "picked_you"}
    # It's in the list, not one more banner to answer.
    store.create_bank_card(theo.id, "Visa")
    his = _client(theo.email)
    assert "wants to race you!" not in his.get("/").text
    assert "Accept Maya" in his.get("/").text

    done = his.post(f"/people/{maya.id}/pick")
    assert "You're racing Maya!" in done.text
    assert done.headers["HX-Trigger-After-Settle"] == "friend-added"
    assert _friends(store, maya) == ["Priya", "Theo"]
    assert _known(store, theo) == {}
    for user in (maya, theo):
        assert ".private" not in _client(user.email).get("/settings").text.replace(
            user.email, ""
        )
    # Maya, who picked first, is told.
    [news] = store.get_sharing(maya).news_for(maya)
    assert news.other_label == "Theo"


def test_a_pick_can_be_taken_back_or_declined(store, circle):  # noqa: F811
    _, maya, theo, _ = circle
    client = _client(maya.email)
    client.post(f"/people/{theo.id}/pick")
    client.post(f"/people/{theo.id}/unpick")
    assert _known(store, theo) == {"Maya": "open"}
    client.post(f"/people/{theo.id}/pick")
    [pick] = store.get_incoming_invites(theo)
    assert pick.other_email is None
    his = _client(theo.email)
    assert "Wants to race you" in his.get("/settings").text
    his.post(f"/settings/sharing/{pick.share.id}/remove")
    assert _known(store, theo) == {"Maya": "open"}
    # Racing already: there's no pick to take back.
    his.post(f"/people/{maya.id}/pick")
    client.post(f"/people/{theo.id}/pick")
    client.post(f"/people/{theo.id}/unpick")
    assert _friends(store, maya) == ["Priya", "Theo"]


# --- Asking to show names ---


def test_the_dashboard_asks_once(store, circle):  # noqa: F811
    hana = circle[3]
    client = _client(hana.email)
    assert not _page(client).select("#names-ask")  # no rides yet
    store.create_bank_card(hana.id, "Visa")
    ask = _page(client).select_one("#names-ask")
    assert "2 friends of friends are on ClipperTV" in _words(ask)
    assert "Maya" not in _words(ask)

    client.post("/people/names", data={"answer": "no"})
    page = _page(client)
    assert not page.select("#names-ask") and not page.select("#people li")
    assert "Hana" not in _known(store, circle[1])

    # Settings has the switch, both ways.
    html = client.post("/settings/sharing/names", data={"shown": "true"}).text
    assert "Turn off</button>" in html
    assert _known(store, hana) == {"Maya": "open", "Theo": "open"}
    assert "Hana" in _known(store, circle[1])
    client.post("/settings/sharing/names", data={"shown": "false"})
    assert "Hana" not in _known(store, circle[1])


def test_a_new_rider_sees_the_link_owners_friends(store, circle):  # noqa: F811
    priya = circle[0]
    link = f"/race/{priya.handle}/{priya.race_code}"
    bob = _client("bob@example.com")
    bob.post(link)  # no name given
    page = _page(bob, link)
    assert "Know any of Priya's friends?" in _words(page.select_one("#people"))
    assert "Maya" not in page.text
    shown = bob.post("/people/names", data={"answer": "yes", "name": "Bob"})
    assert "Theo" in shown.text and "once they let people find them" in shown.text
    assert "Know any" not in shown.text
    assert _known(store, circle[1])["Bob"] == "open"
