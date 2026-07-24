"""Symmetric encrypt/decrypt helpers for sensitive values at rest."""

import base64
import hashlib

from cryptography.fernet import Fernet, InvalidToken

from config.settings import get_settings


class EncryptionException(Exception):
    """Raised when decrypt fails (tampered/wrong key/invalid ciphertext)."""

    def __init__(self, message: str = "Decryption failed") -> None:
        self.message = message
        super().__init__(message)


def _fernet() -> Fernet:
    # Domain-separated key derived from JWT_SECRET so we don't add a new env var yet.
    digest = hashlib.sha256(
        b"leadforge-fernet-v1:" + get_settings().JWT_SECRET.encode("utf-8")
    ).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def encrypt(plaintext: str) -> str:
    return _fernet().encrypt(plaintext.encode("utf-8")).decode("utf-8")


def decrypt(ciphertext: str) -> str:
    try:
        return _fernet().decrypt(ciphertext.encode("utf-8")).decode("utf-8")
    except InvalidToken as exc:
        raise EncryptionException("Decryption failed") from exc
