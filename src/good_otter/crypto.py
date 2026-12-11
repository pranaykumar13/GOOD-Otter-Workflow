"""Encrypt connected-account tokens before they touch a row."""

from __future__ import annotations

import hashlib
import os

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from good_otter.settings import token_encryption_key


def _aes(secret: str) -> AESGCM:
    return AESGCM(hashlib.sha256(secret.encode("utf-8")).digest())


def encrypt_token(plaintext: str, *, secret: str | None = None) -> bytes:
    key = secret if secret is not None else token_encryption_key()
    nonce = os.urandom(12)
    ciphertext = _aes(key).encrypt(nonce, plaintext.encode("utf-8"), None)
    return nonce + ciphertext


def decrypt_token(blob: bytes, *, secret: str | None = None) -> str:
    key = secret if secret is not None else token_encryption_key()
    nonce, ciphertext = blob[:12], blob[12:]
    return _aes(key).decrypt(nonce, ciphertext, None).decode("utf-8")
