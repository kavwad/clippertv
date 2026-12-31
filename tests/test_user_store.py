"""Integration tests for user store."""

from uuid import uuid4

import pytest

from clippertv.auth.crypto import CredentialEncryption
from clippertv.data.user_store import UserStore
from clippertv.ingest.clipper import AccountCard


@pytest.fixture
def db_client():
    """In-memory database — isolated per test, never touches production Turso."""
    import libsql

    from clippertv.data.migrate import migrate

    client = libsql.connect(":memory:")
    migrate(client)
    return client


@pytest.fixture
def crypto_service():
    """Create crypto service for testing."""
    test_key = CredentialEncryption.generate_key()
    return CredentialEncryption(encryption_key=test_key)


@pytest.fixture
def user_store(db_client, crypto_service):
    """Create user store for testing."""
    return UserStore(client=db_client, crypto=crypto_service)


def _unique_email(prefix: str = "test") -> str:
    return f"{prefix}_{uuid4().hex[:8]}@example.com"


class TestUserStore:
    """Integration tests for UserStore."""

    def test_create_user(self, user_store):
        """A new user starts with no Clipper credentials."""
        email = _unique_email("create")
        user = user_store.create_user(email)

        assert user.id
        assert user.email == email
        assert user.credentials_encrypted is None
        assert user.needs_reauth is False

    def test_create_user_lowercases_email(self, user_store):
        user = user_store.create_user("Mixed.Case@Example.com")
        assert user.email == "mixed.case@example.com"

    def test_create_duplicate_user_raises_error(self, user_store):
        """Test that creating duplicate user raises error."""
        email = _unique_email("duplicate")
        user_store.create_user(email)

        with pytest.raises(ValueError, match="already exists"):
            user_store.create_user(email)

    def test_get_user_by_email(self, user_store):
        """Test retrieving user by email."""
        email = _unique_email("findme")
        created = user_store.create_user(email)

        found = user_store.get_user_by_email(email)
        assert found is not None
        assert found.id == created.id

    def test_get_user_by_email_ignores_case(self, user_store, db_client):
        """Rows saved before sign-in moved to Cloudflare may be mixed-case."""
        db_client.execute(
            "INSERT INTO users (id, email) VALUES ('u1', ?)",
            ["Old.User@Example.com"],
        )
        found = user_store.get_user_by_email("old.user@example.com")
        assert found is not None
        assert found.id == "u1"

    def test_get_user_by_email_not_found(self, user_store):
        """Test retrieving non-existent user returns None."""
        assert user_store.get_user_by_email("nonexistent@example.com") is None

    def test_get_user_by_id(self, user_store):
        """Test retrieving user by ID."""
        email = _unique_email("findbyid")
        created = user_store.create_user(email)

        found = user_store.get_user_by_id(created.id)
        assert found is not None
        assert found.email == email

    def test_get_or_create_user_by_email(self, user_store):
        email = _unique_email("first_visit")
        first = user_store.get_or_create_user_by_email(email)
        again = user_store.get_or_create_user_by_email(email)
        assert first.id == again.id

    def test_set_clipper_credentials(self, user_store):
        """Connecting Clipper stores encrypted creds and clears needs_reauth."""
        user = user_store.create_user(_unique_email("connect"))
        user_store.set_needs_reauth(user.id, True)

        user_store.set_clipper_credentials(user.id, "rider@clipper.test", "pw")

        updated = user_store.get_user_by_id(user.id)
        assert updated.needs_reauth is False
        creds = user_store.decrypt_user_credentials(updated)
        assert creds == {"username": "rider@clipper.test", "password": "pw"}

    def test_fetch_failures_flag_reauth_only_in_a_row(self, user_store):
        """One bad morning doesn't ask the user to reconnect; three do."""
        from datetime import datetime

        user = user_store.create_user(_unique_email("fetch"))
        for expected in (1, 2):
            assert user_store.record_fetch_failure(user.id, flag_reauth_at=3) == (
                expected
            )
            assert user_store.get_user_by_id(user.id).needs_reauth is False
        # Not Clipper's login (e.g. its site was down): never flags.
        assert user_store.record_fetch_failure(user.id, flag_reauth_at=None) == 3
        assert user_store.get_user_by_id(user.id).needs_reauth is False
        assert user_store.record_fetch_failure(user.id, flag_reauth_at=3) == 4
        assert user_store.get_user_by_id(user.id).needs_reauth is True

        user_store.record_fetch_success(user.id, datetime(2026, 12, 19, 13, 5))
        fresh = user_store.get_user_by_id(user.id)
        assert fresh.needs_reauth is False
        assert fresh.fetch_failures == 0
        assert fresh.last_fetched_at == datetime(2026, 12, 19, 13, 5)

    def test_reconnecting_clears_fetch_failures(self, user_store):
        user = user_store.create_user(_unique_email("reconnect"))
        user_store.record_fetch_failure(user.id, flag_reauth_at=1)
        user_store.set_clipper_credentials(user.id, "a@example.com", "pw")
        updated = user_store.get_user_by_id(user.id)
        assert (updated.needs_reauth, updated.fetch_failures) == (False, 0)

    def test_set_needs_reauth(self, user_store):
        """Test toggling needs_reauth flag."""
        user = user_store.create_user(_unique_email("reauth"))
        assert user.needs_reauth is False

        user_store.set_needs_reauth(user.id, True)
        updated = user_store.get_user_by_id(user.id)
        assert updated.needs_reauth is True

        user_store.set_needs_reauth(user.id, False)
        updated = user_store.get_user_by_id(user.id)
        assert updated.needs_reauth is False

    def test_get_all_users_with_credentials(self, user_store):
        """Only users who connected Clipper are returned."""
        with_creds = user_store.create_user(_unique_email("with_creds"))
        user_store.set_clipper_credentials(with_creds.id, "a@b.test", "pw")
        without = user_store.create_user(_unique_email("without_creds"))

        ids = {u.id for u in user_store.get_all_users_with_credentials()}
        assert with_creds.id in ids
        assert without.id not in ids

    def test_decrypt_user_credentials_none(self, user_store):
        user = user_store.create_user(_unique_email("nocreds"))
        assert user_store.decrypt_user_credentials(user) is None


class TestClipperCardStore:
    """Integration tests for Clipper card operations."""

    def test_discover_and_sync_cards(self, user_store):
        """Test auto-discovery of cards from account numbers."""
        email = _unique_email("discover")
        user = user_store.create_user(email)

        cards = user_store.discover_and_sync_cards(user.id, ["111111111", "222222222"])

        assert len(cards) == 2
        assert cards[0].card_name == "Card 1"
        assert cards[1].card_name == "Card 2"
        assert cards[0].account_number == "111111111"

    def test_discover_skips_existing_cards(self, user_store):
        """Test that discovery doesn't duplicate existing cards."""
        email = _unique_email("no_dup")
        user = user_store.create_user(email)

        # First discovery
        user_store.discover_and_sync_cards(user.id, ["111111111"])

        # Second discovery with overlap + new
        cards = user_store.discover_and_sync_cards(user.id, ["111111111", "333333333"])

        assert len(cards) == 2
        assert cards[1].card_name == "Card 2"

    def test_a_card_takes_its_clipper_name_until_renamed_here(self, user_store):
        user = user_store.create_user(_unique_email("nicknames"))
        user_store.discover_and_sync_cards(user.id, ["511", "512", "513"])
        mine = user_store.get_user_clipper_cards(user.id)
        user_store.update_card_name(mine[1].id, "Commute")

        listed = [
            AccountCard("511", "Work"),
            AccountCard("512", "Verso"),
            AccountCard("513"),
            AccountCard("514", "Spare"),
        ]
        for _ in range(2):
            user_store.sync_listed_cards(user.id, listed)
            cards = user_store.get_user_clipper_cards(user.id)
            assert {c.account_number: c.card_name for c in cards} == {
                "511": "Work",
                "512": "Commute",
                "513": "Card 3",
                "514": "Spare",
            }
        assert user_store.get_user_by_id(user.id).clipper_card_count == 4

    def test_update_card_name(self, user_store):
        """Test renaming a card."""
        email = _unique_email("rename")
        user = user_store.create_user(email)
        cards = user_store.discover_and_sync_cards(user.id, ["123456789"])

        user_store.update_card_name(cards[0].id, "My BART Card")

        updated = user_store.get_clipper_card(cards[0].id)
        assert updated.card_name == "My BART Card"

    def test_hidden_card_is_kept_and_not_rediscovered(self, user_store):
        """Hiding keeps the card, and the import doesn't add it back."""
        email = _unique_email("hide")
        user = user_store.create_user(email)
        cards = user_store.discover_and_sync_cards(user.id, ["555555555"])

        user_store.set_card_hidden(cards[0].id, True)
        assert user_store.get_clipper_card(cards[0].id).hidden
        assert user_store.get_user_clipper_cards(user.id) == []

        again = user_store.discover_and_sync_cards(user.id, ["555555555"])
        assert [c.id for c in again] == [cards[0].id]

        user_store.set_card_hidden(cards[0].id, False)
        assert [c.id for c in user_store.get_user_clipper_cards(user.id)] == [
            cards[0].id
        ]

    def test_get_user_clipper_cards_empty(self, user_store):
        """Test getting cards for user with no cards."""
        email = _unique_email("nocards")
        user = user_store.create_user(email)

        cards = user_store.get_user_clipper_cards(user.id)
        assert cards == []


class TestComparisonSharing:
    """Mutual, invite-and-accept comparison links."""

    @pytest.fixture
    def pair(self, user_store):
        alice = user_store.create_user(_unique_email("alice"))
        bob = user_store.create_user(_unique_email("bob"))
        user_store.discover_and_sync_cards(alice.id, ["111", "222"])
        user_store.discover_and_sync_cards(bob.id, ["333"])
        return alice, bob

    def _accounts(self, user_store, user):
        shown = [c for c in user_store.get_user_clipper_cards(user.id) if not c.hidden]
        return [
            (u.id, [c.account_number for c in cards])
            for u, cards in user_store.get_comparison_cards(user, shown)
        ]

    def test_no_links_compares_only_self(self, user_store, pair):
        alice, _ = pair
        assert self._accounts(user_store, alice) == [(alice.id, ["111", "222"])]

    def test_pending_invite_shares_nothing(self, user_store, pair):
        alice, bob = pair
        assert user_store.invite_to_compare(alice, bob.email) == "invited"
        assert self._accounts(user_store, alice) == [(alice.id, ["111", "222"])]
        assert self._accounts(user_store, bob) == [(bob.id, ["333"])]

    def test_accepted_invite_is_mutual(self, user_store, pair):
        alice, bob = pair
        user_store.invite_to_compare(alice, bob.email.upper())
        [invite] = user_store.get_incoming_invites(bob)
        assert invite.other_email == alice.email

        assert user_store.accept_invite(bob, invite.share.id)

        assert self._accounts(user_store, alice) == [
            (alice.id, ["111", "222"]),
            (bob.id, ["333"]),
        ]
        assert self._accounts(user_store, bob) == [
            (bob.id, ["333"]),
            (alice.id, ["111", "222"]),
        ]
        assert user_store.get_incoming_invites(bob) == []
        assert [v.other_email for v in user_store.get_links(alice)] == [bob.email]
        assert [v.other_email for v in user_store.get_links(bob)] == [alice.email]

    def test_only_the_invitee_can_accept(self, user_store, pair):
        alice, bob = pair
        carol = user_store.create_user(_unique_email("carol"))
        user_store.invite_to_compare(alice, bob.email)
        [share] = user_store.get_outgoing_invites(alice)

        assert not user_store.accept_invite(carol, share.share.id)
        assert not user_store.accept_invite(alice, share.share.id)
        assert user_store.get_links(alice) == []

    def test_other_users_never_appear(self, user_store, pair):
        alice, bob = pair
        carol = user_store.create_user(_unique_email("carol"))
        user_store.discover_and_sync_cards(carol.id, ["444"])
        user_store.invite_to_compare(alice, bob.email)
        [invite] = user_store.get_incoming_invites(bob)
        user_store.accept_invite(bob, invite.share.id)

        ids = [uid for uid, _ in self._accounts(user_store, carol)]
        assert ids == [carol.id]
        assert carol.id not in [uid for uid, _ in self._accounts(user_store, alice)]

    def test_invite_before_signup_waits_for_account(self, user_store, pair):
        alice, _ = pair
        email = _unique_email("dana")
        assert user_store.invite_to_compare(alice, email) == "invited"
        dana = user_store.create_user(email)
        [invite] = user_store.get_incoming_invites(dana)
        assert invite.share.inviter_user_id == alice.id

    def test_reverse_invite_accepts(self, user_store, pair):
        alice, bob = pair
        user_store.invite_to_compare(alice, bob.email)
        assert user_store.invite_to_compare(bob, alice.email) == "accepted"
        assert len(user_store.get_links(alice)) == 1
        assert user_store.invite_to_compare(alice, bob.email) == "already_linked"

    def test_duplicate_and_self_invites(self, user_store, pair):
        alice, bob = pair
        assert user_store.invite_to_compare(alice, alice.email) == "self"
        user_store.invite_to_compare(alice, bob.email)
        assert user_store.invite_to_compare(alice, bob.email) == "already_invited"
        assert len(user_store.get_outgoing_invites(alice)) == 1

    def test_either_side_can_remove(self, user_store, pair):
        alice, bob = pair
        user_store.invite_to_compare(alice, bob.email)
        [invite] = user_store.get_incoming_invites(bob)
        user_store.accept_invite(bob, invite.share.id)

        assert user_store.remove_share(bob, invite.share.id)
        assert self._accounts(user_store, alice) == [(alice.id, ["111", "222"])]
        assert user_store.get_links(bob) == []

    def test_outsider_cannot_remove(self, user_store, pair):
        alice, bob = pair
        carol = user_store.create_user(_unique_email("carol"))
        user_store.invite_to_compare(alice, bob.email)
        [share] = user_store.get_outgoing_invites(alice)
        assert not user_store.remove_share(carol, share.share.id)
        assert len(user_store.get_outgoing_invites(alice)) == 1

    def test_display_name_and_public_label(self, user_store, pair):
        alice, _ = pair
        assert "@" not in alice.public_label
        user_store.update_user_name(alice.id, "  Alice W  ")
        updated = user_store.get_user_by_id(alice.id)
        assert updated is not None
        assert updated.public_label == "Alice W"
        user_store.update_user_name(alice.id, "")
        cleared = user_store.get_user_by_id(alice.id)
        assert cleared is not None
        assert cleared.name is None


def test_get_or_create_survives_a_concurrent_create(user_store, monkeypatch):
    """If another request creates the user between our lookup and insert,
    we return that user instead of failing."""
    real_get = user_store.get_user_by_email
    calls = {"n": 0}

    def get_after_race(email):
        calls["n"] += 1
        if calls["n"] == 1:
            user_store.create_user(email)  # the other request wins the race
            return None
        return real_get(email)

    monkeypatch.setattr(user_store, "get_user_by_email", get_after_race)
    user = user_store.get_or_create_user_by_email("race@example.com")
    assert user.email == "race@example.com"
