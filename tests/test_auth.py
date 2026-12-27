"""Testy logowania hasłem i autoryzacji tokenów."""

from uuid import uuid4

import pyotp
import pytest
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials

from app.api.auth_routes import LoginRequest, UserCreateRequest, login, register_user
from app.auth.dependencies import get_current_principal
from app.auth.security import AuthenticatedPrincipal, hash_password
from app.auth.totp import seal_totp
from app.crypto_retention.cipher import decrypt_fragment, encrypt_fragment
from app.models import UserAccount


def test_login_requires_totp_and_rejects_replay(session_factory) -> None:
    """Poprawne hasło wymaga kodu. Kod jest jednorazowy."""
    user_id = uuid4()
    secret = pyotp.random_base32()
    with session_factory() as session:
        session.add(
            UserAccount(
                id=user_id,
                username="test-user",
                password_hash=hash_password("test-password-with-sufficient-length"),
                scopes=["media:decrypt"],
                totp_secret_ciphertext=seal_totp(secret, user_id),
            )
        )
        session.commit()

    with session_factory() as session:
        request = LoginRequest(
            username="test-user", password="test-password-with-sufficient-length"
        )
        with pytest.raises(HTTPException) as no_code:
            login(request, session)
        assert no_code.value.status_code == 401
        request.totp_code = pyotp.TOTP(secret).now()
        response = login(request, session)
        with pytest.raises(HTTPException) as replay:
            login(request, session)
        assert replay.value.status_code == 401
        token = response.access_token
        principal = get_current_principal(
            HTTPAuthorizationCredentials(scheme="Bearer", credentials=token)
        )
        assert principal.has_scope("media:decrypt")
        associated_data = b"test-media-region"
        ciphertext = encrypt_fragment(
            b"original region",
            associated_data=associated_data,
        )
        assert (
            decrypt_fragment(
                ciphertext,
                associated_data=associated_data,
                principal=principal,
            )
            == b"original region"
        )
        with pytest.raises(PermissionError):
            decrypt_fragment(
                ciphertext,
                associated_data=associated_data,
                principal=AuthenticatedPrincipal(
                    subject="test-user",
                    scopes=frozenset(),
                    token_id="test-token",
                ),
            )
        with pytest.raises(HTTPException) as error:
            login(
                LoginRequest(username="test-user", password="incorrect-password"),
                session,
            )
        assert error.value.status_code == 401


def test_register_user_assigns_default_scopes_and_rejects_duplicate(
    session_factory,
) -> None:
    """Rejestracja tworzy zwykłe konto i odrzuca powtórzoną nazwę."""
    with session_factory() as session:
        created = register_user(
            UserCreateRequest(
                username="Nowy-Uzytkownik",
                password="test-password-with-sufficient-length",
            ),
            session,
        )
        assert created.username == "nowy-uzytkownik"
        assert "users:write" not in created.scopes
        assert len(created.totp_secret) == 32
        assert created.totp_qr

        with pytest.raises(HTTPException) as error:
            register_user(
                UserCreateRequest(
                    username="nowy-uzytkownik",
                    password="another-sufficient-password",
                ),
                session,
            )
        assert error.value.status_code == 409
