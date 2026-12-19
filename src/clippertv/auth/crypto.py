"""Encryption utilities for sensitive data."""

import json

from cryptography.fernet import Fernet, InvalidToken


class CredentialEncryption:
    """Encrypt/decrypt Clipper credentials."""

    def __init__(self, encryption_key: str):
        """
        Initialize credential encryption.

        Args:
            encryption_key: Fernet encryption key (base64 encoded)
        """
        self.cipher = Fernet(encryption_key.encode())

    def encrypt_credentials(self, username: str, password: str) -> str:
        """
        Encrypt Clipper login credentials.

        Args:
            username: Clipper account username
            password: Clipper account password

        Returns:
            Encrypted credentials as base64 string
        """
        data = json.dumps({"username": username, "password": password})
        encrypted = self.cipher.encrypt(data.encode())
        return encrypted.decode()

    def decrypt_credentials(self, encrypted: str) -> dict | None:
        """
        Decrypt Clipper login credentials.

        Args:
            encrypted: Encrypted credentials string

        Returns:
            Dictionary with username and password, or None if the token was
            made with another key, was altered, or doesn't hold credentials
        """
        try:
            decrypted = self.cipher.decrypt(encrypted.encode())
            data = json.loads(decrypted.decode())
        except (InvalidToken, ValueError):
            return None
        if not isinstance(data, dict):
            return None
        return data

    @staticmethod
    def generate_key() -> str:
        """
        Generate a new Fernet encryption key.

        Returns:
            Base64 encoded encryption key
        """
        return Fernet.generate_key().decode()
