from datetime import timedelta

import pytest

from security.encryption import EncryptionException, decrypt, encrypt
from security.jwt import TokenException, generate_token, verify_token
from security.password import hash_password, verify_password


def test_jwt_round_trip_returns_original_payload():
    token = generate_token(user_id=42, tenant_id=7)
    payload = verify_token(token)
    assert payload["user_id"] == 42
    assert payload["tenant_id"] == 7
    assert "exp" in payload


def test_expired_token_raises_token_exception():
    token = generate_token(
        user_id=1,
        tenant_id=1,
        expires_delta=timedelta(seconds=-1),
    )
    with pytest.raises(TokenException):
        verify_token(token)


def test_invalid_token_raises_token_exception():
    with pytest.raises(TokenException):
        verify_token("not.a.real.token")


def test_password_hash_verify_round_trip():
    hashed = hash_password("correct horse battery staple")
    assert hashed != "correct horse battery staple"
    assert verify_password("correct horse battery staple", hashed) is True
    assert verify_password("wrong-password", hashed) is False


def test_encrypt_decrypt_round_trip():
    ciphertext = encrypt("sk-tenant-secret")
    assert ciphertext != "sk-tenant-secret"
    assert decrypt(ciphertext) == "sk-tenant-secret"


def test_decrypt_invalid_ciphertext_raises():
    with pytest.raises(EncryptionException):
        decrypt("not-valid-ciphertext")
