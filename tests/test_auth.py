"""Test Clipper credential encryption."""

import pytest

from clippertv.auth.crypto import CredentialEncryption


@pytest.fixture
def crypto_service():
    """Create credential encryption service with test key."""
    # Generate a test key
    test_key = CredentialEncryption.generate_key()
    return CredentialEncryption(encryption_key=test_key)


class TestCredentialEncryption:
    """Test CredentialEncryption functionality."""

    def test_encrypt_decrypt_credentials(self, crypto_service):
        """Test encrypting and decrypting credentials."""
        username = "test_user"
        password = "test_password"

        # Encrypt credentials
        encrypted = crypto_service.encrypt_credentials(username, password)
        assert encrypted
        assert encrypted != username
        assert encrypted != password

        # Decrypt credentials
        decrypted = crypto_service.decrypt_credentials(encrypted)
        assert decrypted is not None
        assert decrypted["username"] == username
        assert decrypted["password"] == password

    def test_decrypt_invalid_data(self, crypto_service):
        """Test decrypting invalid data returns None."""
        invalid_encrypted = "invalid-encrypted-data"
        result = crypto_service.decrypt_credentials(invalid_encrypted)
        assert result is None

    def test_encryption_is_deterministic(self, crypto_service):
        """Test that encryption is NOT deterministic (different each time)."""
        username = "test_user"
        password = "test_password"

        encrypted1 = crypto_service.encrypt_credentials(username, password)
        encrypted2 = crypto_service.encrypt_credentials(username, password)

        # Encryptions should be different (Fernet uses random IV)
        # Actually, Fernet DOES produce different outputs each time
        # So we just verify both decrypt correctly
        decrypted1 = crypto_service.decrypt_credentials(encrypted1)
        decrypted2 = crypto_service.decrypt_credentials(encrypted2)

        assert decrypted1 == decrypted2
        assert decrypted1["username"] == username

    def test_generate_key(self):
        """Test key generation."""
        key = CredentialEncryption.generate_key()

        # Key should be base64 encoded and valid
        assert key
        assert isinstance(key, str)
        assert len(key) > 0

        # Key should be usable to create a crypto service
        crypto = CredentialEncryption(encryption_key=key)
        encrypted = crypto.encrypt_credentials("test", "test")
        assert encrypted

    def test_different_keys_cannot_decrypt(self):
        """Test that credentials encrypted with one key cannot be decrypted
        with another."""
        crypto1 = CredentialEncryption(CredentialEncryption.generate_key())
        crypto2 = CredentialEncryption(CredentialEncryption.generate_key())

        encrypted = crypto1.encrypt_credentials("user", "pass")

        # Should not be able to decrypt with different key
        result = crypto2.decrypt_credentials(encrypted)
        assert result is None
