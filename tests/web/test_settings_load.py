"""Settings loads in one round trip to the database."""

from clippertv.ingest.clipper import AccountCard
from clippertv.web.deps import get_db
from clippertv.web.main import app
from tests.web.test_dashboard_load import _client, env, rider

__all__ = ["env", "rider"]


def test_settings_reads_everything_in_one_go(env, rider):
    """Each statement is a round trip to the database: signing in is one more."""
    store, _conn, db = env
    app.dependency_overrides[get_db] = lambda: db
    client = _client(rider)
    client.get("/settings")  # the first visit makes the forwarding address
    friend = store.create_user("friend@example.com")
    store.invite_to_compare(friend, rider.email)

    db.count = 0
    page = client.get("/settings").text
    assert db.count == 1
    assert "friend@example.com" in page


def test_a_card_with_discount_fares_says_so(env, rider):
    store, _conn, db = env
    app.dependency_overrides[get_db] = lambda: db
    store.sync_listed_cards(rider.id, [AccountCard("900"), AccountCard("901")])
    cards = {c.account_number: c.id for c in store.get_user_clipper_cards(rider.id)}
    store.set_card_type(cards["900"], "Senior")
    store.set_card_type(cards["901"], "Adult")
    page = _client(rider).get("/settings").text
    assert "900 (Senior)" in page
    assert "901 (Adult)" not in page
