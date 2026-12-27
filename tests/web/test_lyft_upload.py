"""Uploading a Lyft data download in Settings."""

import io
import zipfile
from unittest.mock import patch

from clippertv.derive.build import bike_account
from tests.ingest.test_lyft_bike import DOWNLOAD
from tests.web.test_bank_cards import _client, env  # noqa: F401  (fixture)


def _zip(files: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, text in files.items():
            zf.writestr(name, text)
    return buf.getvalue()


def _upload(client, data: bytes, name="lyft_data.zip"):
    return client.post(
        "/settings/lyft/upload",
        files={"file": (name, data, "application/zip")},
    )


def _csv(client, data: bytes, name="lyft_bike_scooters.csv"):
    return client.post(
        "/settings/lyft/upload", files={"file": (name, data, "text/csv")}
    )


@patch("clippertv.web.settings_routes.request_rebuild")
def test_uploading_the_bike_csv_stores_its_rides(rebuild_soon, env):  # noqa: F811
    store, db = env
    user = store.create_user("a@example.com")
    client = _client(user)

    r = _csv(client, DOWNLOAD.encode())
    assert r.status_code == 200
    assert "Added 3 bike rides." in r.text
    rebuild_soon.assert_called_once()
    assert "3 rides uploaded" in r.text
    (card,) = store.get_user_clipper_cards(user.id)
    assert (card.kind, card.account_number) == ("lyft", bike_account(user.id))

    # The same file again adds nothing and needs no rebuild.
    r = _csv(client, DOWNLOAD.encode())
    assert "Nothing new. All 3 rides were already here." in r.text
    assert rebuild_soon.call_count == 1


@patch("clippertv.web.settings_routes.request_rebuild")
def test_the_whole_zip_is_refused_unopened(rebuild_soon, env):  # noqa: F811
    store, _db = env
    user = store.create_user("a@example.com")
    data = _zip(
        {
            "lyft_data/lyft_bike_scooters.csv": DOWNLOAD,
            "lyft_data/rides.csv": "car rides we never want",
        }
    )
    r = _upload(_client(user), data)
    assert "upload only lyft_bike_scooters.csv" in r.text and "banner-error" in r.text
    rebuild_soon.assert_not_called()
    assert store.get_user_clipper_cards(user.id) == []


@patch("clippertv.web.settings_routes.request_rebuild")
def test_another_file_is_explained_not_stored(rebuild_soon, env):  # noqa: F811
    store, _db = env
    user = store.create_user("a@example.com")
    client = _client(user)
    for data in (b"\x89PNG\r\n\xff", b"a,b\n1,2\n"):
        r = _csv(client, data, name="x.csv")
        assert "That isn&#39;t Lyft" in r.text and "banner-error" in r.text
    rebuild_soon.assert_not_called()
    assert store.get_user_clipper_cards(user.id) == []


def test_settings_shows_the_lyft_section(env):  # noqa: F811
    store, _db = env
    user = store.create_user("a@example.com")
    client = _client(user)
    r = client.get("/settings")
    assert "account.lyft.com/privacy/data" in r.text
    assert "@clippertv.app" in r.text
    address = r.text.split('<code id="tap-email">')[1].split("<")[0]
    # Polled until something arrives; a new address replaces the old one.
    assert address in client.get("/settings/tap").text
    renewed = client.post("/settings/tap/renew").text
    assert "@clippertv.app" in renewed and address not in renewed


def test_settings_shows_gmails_confirmation_link(env):  # noqa: F811
    store, db = env
    user = store.create_user("a@example.com")
    client = _client(user)
    client.get("/settings")
    url = "https://mail-settings.google.com/mail/vf-x?a=1&b=2"
    db.execute(
        "UPDATE tap_addresses SET confirm_url = ? WHERE user_id = ?", [url, user.id]
    )
    db.commit()
    r = client.get("/settings/tap").text
    assert 'href="https://mail-settings.google.com/mail/vf-x?a=1&amp;b=2"' in r
    assert "hx-trigger" not in r  # stops polling once it's there
    # A receipt forwarded by hand earlier doesn't hide a newer confirmation...
    db.execute(
        "UPDATE tap_addresses SET last_receipt_at = '2026-12-20 03:00:00',"
        " confirm_at = '2026-12-20 04:00:00' WHERE user_id = ?",
        [user.id],
    )
    db.commit()
    assert "Confirm forwarding" in client.get("/settings/tap").text
    # ...but once forwarded receipts arrive after it, it's done.
    db.execute(
        "UPDATE tap_addresses SET last_receipt_at = '2026-12-20 05:00:00'"
        " WHERE user_id = ?",
        [user.id],
    )
    db.commit()
    assert "Confirm forwarding" not in client.get("/settings/tap").text


def test_deleting_the_account_removes_bike_data(env):  # noqa: F811
    store, db = env
    user = store.create_user("a@example.com")
    from clippertv.ingest.lyft_bike import (
        parse_download_csv,
        parse_history,
        store_download,
        store_history,
    )
    from clippertv.ingest.tap import tap_address
    from tests.ingest.test_lyft_bike import HISTORY

    store_download(db, user.id, parse_download_csv(DOWNLOAD))
    store_history(db, user.id, parse_history(HISTORY))
    tap_address(db, user.id)
    store.delete_user(user)
    for table in ("raw_lyft_ride", "raw_lyft_history", "tap_addresses"):
        assert db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0


def test_lyft_row_opens_only_while_gmails_confirmation_is_new(env):  # noqa: F811
    store, db = env
    user = store.create_user("a@example.com")
    client = _client(user)
    opened = '<details class="fold" id="lyft-bike" open>'

    def settings(confirm_at: str, last_receipt_at: str = "NULL") -> str:
        db.execute(
            f"UPDATE tap_addresses SET confirm_at = {confirm_at},"
            f" last_receipt_at = {last_receipt_at} WHERE user_id = ?",
            [user.id],
        )
        db.commit()
        return client.get("/settings").text

    assert opened not in client.get("/settings").text
    assert opened in settings("datetime('now', '-1 hour')")
    assert opened not in settings("datetime('now', '-2 days')")
    assert opened not in settings("datetime('now', '-1 hour')", "datetime('now')")


@patch("clippertv.web.settings_routes.request_rebuild")
def test_saying_when_a_membership_started(rebuild_soon, env):  # noqa: F811
    store, _db = env
    user = store.create_user("a@example.com")
    client = _client(user)

    def save(membership: str, since: str = "") -> tuple[str, str | None]:
        r = client.post(
            "/settings/lyft/membership",
            data={"membership": membership, "since": since},
        )
        saved = store.get_user_by_id(user.id)
        return r.text, saved.bike_member_since

    assert save("since") == ("Enter the date your membership started.", None)
    assert save("since", "2999-01-01") == ("That date hasn't happened yet.", None)
    rebuild_soon.assert_not_called()
    text, since = save("since", "2025-01-18")
    assert text.startswith("Saved") and since == "2025-01-18"
    rebuild_soon.assert_called_once()
    assert save("never")[1] == "never"
    assert save("always")[1] is None
