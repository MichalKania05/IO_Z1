"""Szyfrowanie odwracalne fragmentów danych algorytmem AES-256-GCM."""

import base64
import binascii
import secrets
from functools import lru_cache

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.auth.security import AuthenticatedPrincipal
from app.config import settings

_FORMAT_VERSION = "v1"
_NONCE_LENGTH_BYTES = 12


class CiphertextError(ValueError):
    """Niepoprawny lub nieautentyczny zaszyfrowany fragment."""


@lru_cache(maxsize=1)
def _get_cipher() -> AESGCM:
    """Tworzy szyfr z klucza z konfiguracji; klucz nie jest zapisywany w pliku."""
    key = base64.b64decode(
        settings.aes_256_key_base64.get_secret_value(),
        validate=True,
    )
    if len(key) != 32:
        raise ValueError("Klucz AES-256 musi mieć dokładnie 32 bajty.")
    return AESGCM(key)


def encrypt_fragment(plaintext: bytes, *, associated_data: bytes) -> str:
    """Szyfruje fragment wraz z kontekstem wiążącym go np. z rekordem."""
    nonce = secrets.token_bytes(_NONCE_LENGTH_BYTES)
    encrypted = _get_cipher().encrypt(nonce, plaintext, associated_data)
    payload = base64.urlsafe_b64encode(nonce + encrypted).decode("ascii").rstrip("=")
    return f"{_FORMAT_VERSION}.{payload}"


def decrypt_fragment(
    ciphertext: str,
    *,
    associated_data: bytes,
    principal: AuthenticatedPrincipal,
) -> bytes:
    """Odszyfrowuje dane dla tożsamości z właściwym zakresem."""
    if not principal.has_scope("media:decrypt"):
        raise PermissionError("Do odszyfrowania wymagany jest zakres media:decrypt.")
    return open_fragment(ciphertext, associated_data=associated_data)


def open_fragment(ciphertext: str, *, associated_data: bytes) -> bytes:
    """Odczyt w obrębie zaufanego komponentu."""
    try:
        version, encoded_payload = ciphertext.split(".", maxsplit=1)
        if version != _FORMAT_VERSION:
            raise CiphertextError("Nieobsługiwana wersja zaszyfrowanych danych.")
        payload = base64.b64decode(
            encoded_payload + "=" * (-len(encoded_payload) % 4),
            altchars=b"-_",
            validate=True,
        )
    except (ValueError, binascii.Error) as error:
        if isinstance(error, CiphertextError):
            raise
        raise CiphertextError("Niepoprawny format zaszyfrowanych danych.") from error

    if len(payload) < _NONCE_LENGTH_BYTES + 16:
        raise CiphertextError("Zaszyfrowane dane są niekompletne.")

    try:
        return _get_cipher().decrypt(
            payload[:_NONCE_LENGTH_BYTES],
            payload[_NONCE_LENGTH_BYTES:],
            associated_data,
        )
    except InvalidTag as error:
        raise CiphertextError("Nie można uwierzytelnić zaszyfrowanych danych.") from error
