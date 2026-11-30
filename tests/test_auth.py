"""Testy logowania hasłem i autoryzacji tokenów."""

import pytest
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials

from app.api.auth_routes import LoginRequest, UserCreateRequest, login, register_user
from app.auth.dependencies import get_current_principal
from app.auth.security import AuthenticatedPrincipal, hash_password
from app.crypto_retention.cipher import decrypt_fragment, encrypt_fragment
from app.models import UserAccount


def test_login_with_password_issues_scoped_access_token(session_factory) -> None:
    """Logowanie przyjmuje samo hasło i zachowuje zakresy w tokenie."""
    with session_factory() as session:
        session.add(
            UserAccount(
                username="test-user",
                password_hash=hash_password("test-password-with-sufficient-length"),
                scopes=["media:decrypt"],
            )
        )
        session.commit()

    with session_factory() as session:
        response = login(
            LoginRequest(
                username="test-user",
                password="test-password-with-sufficient-length",
            ),
            session,
        )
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

        with pytest.raises(HTTPException) as error:
            register_user(
                UserCreateRequest(
                    username="nowy-uzytkownik",
                    password="another-sufficient-password",
                ),
                session,
            )
        assert error.value.status_code == 409
