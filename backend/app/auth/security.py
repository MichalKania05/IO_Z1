"""Operacje uwierzytelniania hasłem oraz wystawiania tokenów dostępu."""

import secrets
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

from app.config import settings

_password_hasher = PasswordHasher()


@dataclass(frozen=True)
class AuthenticatedPrincipal:
    """Tożsamość z poprawnie zweryfikowanego tokenu JWT."""

    subject: str
    scopes: frozenset[str]
    token_id: str

    def has_scope(self, scope: str) -> bool:
        """Sprawdza, czy tożsamość ma wskazane uprawnienie."""
        return scope in self.scopes


def hash_password(password: str) -> str:
    """Haszuje hasło algorytmem Argon2id."""
    if not password:
        raise ValueError("Hasło nie może być puste.")
    return _password_hasher.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    """Weryfikuje hasło bez ujawniania, która część logowania była błędna."""
    try:
        return _password_hasher.verify(password_hash, password)
    except (VerificationError, InvalidHashError):
        return False


def create_access_token(
    *,
    user_id: str,
    scopes: Iterable[str],
) -> str:
    """Tworzy token po weryfikacji dwóch składników."""
    normalized_scopes = sorted(set(scopes))
    if any(
        not scope or any(character.isspace() for character in scope)
        for scope in normalized_scopes
    ):
        raise ValueError("Zakresy uprawnień muszą być niepustymi nazwami bez spacji.")

    now = datetime.now(UTC)
    claims = {
        "sub": user_id,
        "scope": " ".join(normalized_scopes),
        "amr": ["pwd", "otp"],
        "iss": settings.jwt_issuer,
        "aud": settings.jwt_audience,
        "iat": now,
        "nbf": now,
        "exp": now + timedelta(minutes=settings.jwt_access_token_minutes),
        "jti": secrets.token_urlsafe(24),
    }
    return jwt.encode(
        claims,
        settings.jwt_secret_key.get_secret_value(),
        algorithm="HS256",
    )
