"""Settings loads in one round trip to the database."""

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
