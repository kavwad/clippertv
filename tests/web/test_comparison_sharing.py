"""End-to-end tests for comparison sharing through the web routes."""

from datetime import datetime

import libsql
import pytest
from fastapi.testclient import TestClient

from clippertv.auth.crypto import CredentialEncryption
from clippertv.data.db import Database
from clippertv.data.migrate import migrate
from clippertv.data.queries import QueryLayer
from clippertv.data.user_store import UserStore
from clippertv.derive.build import bike_account
from clippertv.derive.modes import LYFT_BIKE, OPERATORS
from clippertv.derive.rebuild import rebuild
from clippertv.ingest.lyft_bike import ensure_bike_card
from clippertv.web import auth as web_auth
from clippertv.web.auth_routes import SYSTEMS
from clippertv.web.cf_access import HEADER_NAME, AccessVerifier
from clippertv.web.deps import get_db, get_queries, get_user_store
from clippertv.web.main import app
from clippertv.web.rider_colors import OWN


@pytest.fixture
def store(monkeypatch):
    conn = libsql.connect(":memory:")
    migrate(conn)
    store = UserStore(
        client=conn,
        crypto=CredentialEncryption(CredentialEncryption.generate_key()),
    )
    app.dependency_overrides[get_user_store] = lambda: store
    app.dependency_overrides[get_queries] = lambda: QueryLayer(conn)
    app.dependency_overrides[get_db] = lambda: Database(lambda: conn)
    # Stand in for Cloudflare Access: the "token" is just the signed-in email.
    # Signature checks are covered in test_access_auth.py.
    monkeypatch.setattr(web_auth.EnvConfig, "CF_ACCESS_TEAM_DOMAIN", "t.example")
    monkeypatch.setattr(web_auth.EnvConfig, "CF_ACCESS_AUD", "aud")
    monkeypatch.setattr(AccessVerifier, "email_from_token", lambda _self, t: t)
    yield store
    app.dependency_overrides.clear()


def _add_trips(store, account: str, months: list[str]) -> None:
    """Store one CSV ride per month and rebuild the totals the dashboard reads."""
    for i, month in enumerate(months):
        store.client.execute(
            "INSERT INTO raw_csv (trip_id, account_number, start_datetime, fare,"
            " operator) VALUES (?, ?, ?, 2.5, 'BART')",
            [f"{account}-{i}", account, f"{month}-05T08:00:00"],
        )
    store.client.commit()
    conn = store.client
    rebuild(Database(lambda: conn))


def _client(store, user) -> TestClient:
    return TestClient(app, headers={HEADER_NAME: user.email})


def _connected_user(store, email: str):
    """A user who has connected Clipper and been fetched since."""
    user = store.create_user(email)
    store.set_clipper_credentials(user.id, "clipper@example.com", "pw")
    store.record_fetch_success(user.id, datetime(2026, 12, 1, 13))
    return user


@pytest.fixture
def people(store):
    alice = store.create_user("alice@example.com")
    bob = store.create_user("bob@example.com")
    carol = store.create_user("carol@example.com")
    for user, acct in [(alice, "111"), (bob, "222"), (carol, "333")]:
        store.discover_and_sync_cards(user.id, [acct])
        _add_trips(store, acct, ["2026-01", "2026-02"])
    return alice, bob, carol


def _labels(client) -> list[str]:
    resp = client.get("/api/comparison")
    assert resp.status_code == 200
    return [d["label"] for d in resp.json()["datasets"]]


def test_without_friends_nothing_is_compared(store, people):
    alice, _, _ = people
    _bike_rides(store, alice, ["2026-01"])
    nothing = {"labels": [], "datasets": []}
    data = _client(store, alice).get("/api/comparison").json()
    assert data == {**nothing, "bike": nothing, "friends": False}


def test_more_friends_take_no_more_queries(store, people, monkeypatch):
    alice, bob, carol = people
    client = _client(store, alice)
    statements: list[str] = []
    real = store.client.execute

    class Counting:
        def execute(self, sql, *args):
            statements.append(sql)
            return real(sql, *args)

        def __getattr__(self, name):
            return getattr(real.__self__, name)

    def queries() -> int:
        statements.clear()
        _labels(client)
        return len(statements)

    for friend in (bob, carol):
        store.invite_to_compare(alice, friend.email)
        [invite] = store.get_incoming_invites(friend)
        store.accept_invite(friend, invite.share.id)
        if friend is bob:
            monkeypatch.setattr(store, "client", Counting())
            one = queries()
    assert queries() == one > 0


def _bike_rides(store, user, months: list[str]) -> None:
    conn = store.client
    ensure_bike_card(Database(lambda: conn), user.id)
    _add_trips(store, bike_account(user.id), months)


def test_lyft_bike_is_its_own_race(store, people):
    alice, bob, carol = people
    _bike_rides(store, alice, ["2026-01"])
    client = _client(store, alice)
    # The bike race has only the people who ride Lyft Bike, and each person
    # keeps their transit color.
    for friend in (bob, carol):
        store.invite_to_compare(alice, friend.email)
        [invite] = store.get_incoming_invites(friend)
        store.accept_invite(friend, invite.share.id)
    _bike_rides(store, carol, ["2026-02"])
    data = client.get("/api/comparison").json()
    assert data["datasets"][0]["data"] == [1, 1]  # transit leaves the bike out
    color = {d["label"]: d["borderColor"] for d in data["datasets"]}
    bike = data["bike"]["datasets"]
    assert [d["label"] for d in bike] == ["Alice", "Carol"]
    assert [d["borderColor"] for d in bike] == [color["Alice"], color["Carol"]]


def test_everyone_sees_themselves_in_gold(store, people):
    alice, bob, carol = people
    for user in (alice, bob):
        store.invite_to_compare(user, carol.email)
        [invite] = store.get_incoming_invites(carol)
        store.accept_invite(carol, invite.share.id)
    # Bob rides only Lyft Bike, so he isn't in the transit race his friend is.
    store.client.execute("DELETE FROM clipper_cards WHERE account_number = '222'")
    _bike_rides(store, bob, ["2026-01"])
    for user, race in ((alice, "transit"), (carol, "transit"), (bob, "bike")):
        data = _client(store, user).get("/api/comparison").json()
        lines = (data["bike"] if race == "bike" else data)["datasets"]
        assert lines[0]["label"] == user.public_label
        assert lines[0]["borderColor"] == OWN
        everyone = data["datasets"] + data["bike"]["datasets"]
        gold = {d["label"] for d in everyone if d["borderColor"] == OWN}
        assert gold == {user.public_label}
        # The chart keeps this line bold when it fades a crowd.
        assert data["me"] == user.public_label


def test_no_lyft_bike_no_bike_race(store, people):
    alice, bob, _ = people
    store.invite_to_compare(alice, bob.email)
    [invite] = store.get_incoming_invites(bob)
    store.accept_invite(bob, invite.share.id)
    bike = _client(store, alice).get("/api/comparison").json()["bike"]
    assert bike == {"labels": [], "datasets": []}


def test_invite_accept_then_both_see_each_other(store, people):
    alice, bob, carol = people
    alice_client, bob_client = _client(store, alice), _client(store, bob)

    store.invite_to_compare(alice, bob.email)
    assert _labels(bob_client) == []  # pending shares nothing

    [invite] = store.get_incoming_invites(bob)
    resp = bob_client.post(f"/settings/sharing/{invite.share.id}/accept")
    assert resp.status_code == 200

    assert _labels(alice_client) == ["Alice", "Bob"]
    assert _labels(bob_client) == ["Bob", "Alice"]
    assert _labels(_client(store, carol)) == []


def test_friends_are_compared_over_the_viewers_months_only(store, people):
    alice, bob, _ = people
    new = _connected_user(store, "new@example.com")  # fetched December 1
    store.discover_and_sync_cards(new.id, ["444"])
    _add_trips(store, "444", ["2026-02", "2026-04"])
    for friend in (alice, bob):
        store.invite_to_compare(new, friend.email)
        [invite] = store.get_incoming_invites(friend)
        store.accept_invite(friend, invite.share.id)
    store.record_fetch_success(bob.id, datetime(2026, 4, 10, 13))

    data = _client(store, new).get("/api/comparison").json()
    # Alice and Bob rode in January too, but the viewer's data starts later.
    assert (data["labels"][0], data["labels"][-1]) == ("Feb 2026", "Nov 2026")
    lines = {d["label"]: d["data"] for d in data["datasets"]}
    assert lines["New"] == [1, 0, 1] + [0] * 7
    assert lines["Alice"] == [1] + [None] * 9  # nothing known after February
    assert lines["Bob"] == [1, 0] + [None] * 8  # April was cut short

    # Alice sees her own months, where the new rider's line starts late.
    data = _client(store, alice).get("/api/comparison").json()
    assert data["labels"] == ["Jan 2026", "Feb 2026"]
    assert [d["data"] for d in data["datasets"]] == [[1, 1], [None, 1]]


def test_nothing_is_compared_before_the_viewers_first_month_ends(store, people):
    alice, _, _ = people
    new = _connected_user(store, "new@example.com")
    store.record_fetch_success(new.id, datetime(2026, 12, 20, 13))
    store.discover_and_sync_cards(new.id, ["444"])
    _add_trips(store, "444", ["2026-12"])
    store.invite_to_compare(new, alice.email)
    [invite] = store.get_incoming_invites(alice)
    store.accept_invite(alice, invite.share.id)
    data = _client(store, new).get("/api/comparison").json()
    assert data["labels"] == data["bike"]["labels"] == []


def test_activity_chart_shows_empty_months_but_not_an_unfinished_one(store):
    user = _connected_user(store, "rider@example.com")
    store.record_fetch_success(user.id, datetime(2026, 6, 10, 13))
    store.discover_and_sync_cards(user.id, ["555"])
    client = _client(store, user)
    _add_trips(store, "555", ["2026-06"])
    # Only an unfinished month so far: better than no chart.
    assert client.get("/api/trips").json()["periods"] == ["2026-06"]

    store.discover_and_sync_cards(user.id, ["555", "666"])
    _add_trips(store, "666", ["2026-01", "2026-03"])
    data = client.get("/api/trips").json()
    assert data["periods"] == [f"2026-0{m}" for m in range(1, 6)]
    assert data["datasets"][0]["data"] == [1, 0, 1, 0, 0]


def test_labels_never_expose_email(store, people):
    alice, bob, _ = people
    store.update_user_name(bob.id, "Alice")  # collides with alice's label
    store.invite_to_compare(alice, bob.email)
    [invite] = store.get_incoming_invites(bob)
    store.accept_invite(bob, invite.share.id)

    labels = _labels(_client(store, alice))
    assert labels == ["Alice", "Alice (2)"]
    assert not any("@" in label for label in labels)


def test_viewer_without_cards_still_sees_linked_friend(store, people):
    alice, bob, _ = people
    store.invite_to_compare(alice, bob.email)
    [invite] = store.get_incoming_invites(bob)
    store.accept_invite(bob, invite.share.id)
    for card in store.get_user_clipper_cards(alice.id):
        store.set_card_hidden(card.id, True)

    assert _labels(_client(store, alice)) == ["Bob"]


def test_settings_page_renders_sharing(store, people):
    alice, bob, _ = people
    store.invite_to_compare(bob, alice.email)
    resp = _client(store, alice).get("/settings")
    assert resp.status_code == 200
    assert "Wants to race you" in resp.text
    assert "panorama" not in resp.text
    assert "bob@example.com" in resp.text


def test_dashboard_with_card_before_first_import(store):
    user = _connected_user(store, "new@example.com")
    store.discover_and_sync_cards(user.id, ["444"])
    html = _client(store, user).get("/").text
    assert "No rides found" in html
    assert "Monthly activity" not in html


def test_dashboard_compares_recorded_months(store):
    user = _connected_user(store, "rider@example.com")
    store.discover_and_sync_cards(user.id, ["555"])
    client = _client(store, user)
    _add_trips(store, "555", ["2025-11"])
    html = client.get("/").text
    # A first month has nothing to compare with, so it says nothing.
    assert "than" not in html.split('<dl class="totals"')[1].split("</dl>")[0]

    store.discover_and_sync_cards(user.id, ["555", "666"])
    _add_trips(store, "666", ["2026-01"])
    html = client.get("/").text
    assert ">January</button>" in html
    assert "Same as Nov 2025" in html
    assert "Year to date" not in html


def test_static_files_skip_sign_in(store, monkeypatch):
    """Static assets never resolve a user, so they never touch the database."""

    def fail(_email):
        raise AssertionError("static file looked up a user")

    monkeypatch.setattr(store, "get_or_create_user_by_email", fail)
    resp = TestClient(app, headers={HEADER_NAME: "a@example.com"}).get(
        "/static/style.css"
    )
    assert resp.status_code == 200


def test_signed_out_requests_go_to_login(store):
    client = TestClient(app, follow_redirects=False)
    resp = client.get("/settings")
    assert resp.status_code == 303
    assert resp.headers["location"] == "/login"
    resp = client.get("/api/trips", headers={"HX-Request": "true"})
    assert resp.status_code == 401
    assert resp.headers["HX-Redirect"] == "/login"
    assert client.get("/login").status_code == 401


def test_signed_out_home_page_is_the_link_preview(store):
    """The home page is public at Cloudflare so chat apps can unfurl it: signed out, it
    answers 200 with the preview tags and a sign-in link, and no database."""

    def broken():
        raise RuntimeError("database unavailable")

    app.dependency_overrides[get_user_store] = broken
    app.dependency_overrides[get_queries] = broken
    resp = TestClient(app, follow_redirects=False).get("/")
    assert resp.status_code == 200
    html = resp.text
    assert 'property="og:image" content="http' in html
    assert "/static/og-card.jpg?v=" in html
    assert 'rel="apple-touch-icon" href="/static/apple-touch-icon.png?v=' in html
    assert 'rel="manifest" href="/static/manifest.webmanifest?v=' in html
    assert 'name="twitter:card" content="summary_large_image"' in html
    assert '/login">Tap on</a>' in html


def test_page_shows_signed_in_user_and_reauth_banner(store):
    user = _connected_user(store, "banner@example.com")
    store.set_needs_reauth(user.id, True)
    html = _client(store, user).get("/settings").text
    assert "Signed in as banner@example.com" in html
    assert "<span>Tap off</span>" in html
    html = _client(store, user).get("/").text
    assert "Your Clipper password needs updating" in html


def test_signed_out_page_needs_no_database(store):
    """Anonymous requests never build the user store, so /login still renders
    when the database or ENCRYPTION_KEY is unavailable."""

    def broken():
        raise RuntimeError("database unavailable")

    app.dependency_overrides[get_user_store] = broken
    resp = TestClient(app, follow_redirects=False).get("/login")
    assert resp.status_code == 401


def test_signed_out_page_lists_every_system(store):
    """A system the app learns to read has to join the carousel too."""
    known = set(OPERATORS.values()) | {LYFT_BIKE}
    assert known <= set(SYSTEMS)
    assert len(SYSTEMS) == len(set(SYSTEMS))
    html = TestClient(app, follow_redirects=False).get("/").text
    for name in SYSTEMS:
        assert html.count(f">{name}</li>") == 2  # the loop's two copies


def test_hiding_a_card_leaves_its_trips_out_and_showing_brings_them_back(store):
    user = _connected_user(store, "hider@example.com")
    [card] = store.discover_and_sync_cards(user.id, ["777"])
    _add_trips(store, "777", ["2026-01", "2026-02"])
    client = _client(store, user)
    assert sum(client.get("/api/trips").json()["datasets"][0]["data"]) == 2

    resp = client.post(f"/settings/cards/{card.id}/visibility", data={"hidden": "true"})
    assert resp.status_code == 200
    assert "hidden from the dashboard" in resp.text
    assert client.get("/api/trips").json()["datasets"] == []
    page = client.get("/").text
    assert "Your card is hidden" in page and "/settings#clipper-account" in page
    # Still listed in Settings, so it can be shown again.
    assert "777" in client.get("/settings").text

    client.post(f"/settings/cards/{card.id}/visibility", data={"hidden": "false"})
    assert sum(client.get("/api/trips").json()["datasets"][0]["data"]) == 2


def test_someone_else_cannot_hide_your_card(store):
    owner = _connected_user(store, "owner@example.com")
    [card] = store.discover_and_sync_cards(owner.id, ["888"])
    other = _connected_user(store, "other@example.com")
    resp = _client(store, other).post(
        f"/settings/cards/{card.id}/visibility", data={"hidden": "true"}
    )
    assert resp.status_code == 404
    assert not store.get_clipper_card(card.id).hidden


def test_a_month_with_only_a_pass_is_not_this_month(store):
    user = _connected_user(store, "passholder@example.com")
    store.discover_and_sync_cards(user.id, ["1010"])
    _add_trips(store, "1010", ["2026-02"])
    store.client.execute(
        "INSERT INTO monthly_totals VALUES ('1010', '2026-03', 'Caltrain', 0, 0,"
        " 0, 184.8, 0)"
    )
    store.client.commit()
    html = _client(store, user).get("/").text
    assert "February 2026" in html


def test_home_screen_icons_are_served():
    client = TestClient(app)
    icon = client.get("/static/apple-touch-icon.png")
    assert icon.status_code == 200
    assert icon.headers["content-type"] == "image/png"
    manifest = client.get("/static/manifest.webmanifest")
    assert manifest.headers["content-type"].startswith("application/manifest+json")
    for entry in manifest.json()["icons"]:
        assert client.get(entry["src"]).status_code == 200
