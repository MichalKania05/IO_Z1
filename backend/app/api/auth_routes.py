"""Endpointy bootstrapu konta, logowania i administracji użytkownikami."""

import base64
import hmac
from io import BytesIO

import pyotp
import qrcode
from qrcode.image.svg import SvgPathImage
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Header, HTTPException, status
from pydantic import BaseModel, Field, SecretStr
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.auth.dependencies import require_scopes
from app.auth.security import (
    AuthenticatedPrincipal,
    create_access_token,
    hash_password,
    verify_password,
)
from app.auth.totp import consume_totp, provision_totp, seal_totp
from app.config import settings
from app.database import get_db
from app.models import AuditLog, BootstrapState, UserAccount
from app.services.runtime import ALLOWED_SCOPES, DEFAULT_USER_SCOPES

router = APIRouter(prefix="/auth", tags=["uwierzytelnianie"])
DbSession = Annotated[Session, Depends(get_db)]


class LoginRequest(BaseModel):
    """Dane logowania."""

    username: str = Field(min_length=1, max_length=255)
    password: SecretStr = Field(min_length=1, max_length=1024)
    totp_code: str = Field(default="", max_length=6)


class TokenResponse(BaseModel):
    """Krótko żyjący token dostępu."""

    access_token: str
    token_type: str = "bearer"
    expires_in: int


class UserCreateRequest(BaseModel):
    """Dane nowego użytkownika."""

    username: str = Field(min_length=3, max_length=255)
    password: SecretStr
    scopes: list[str] = Field(
        default_factory=lambda: sorted(DEFAULT_USER_SCOPES),
        max_length=20,
    )


class UserCreatedResponse(BaseModel):
    """Dane utworzonego konta."""

    user_id: UUID
    username: str
    scopes: list[str]
    totp_secret: str
    totp_qr: str


def _audit_auth_event(session: Session, action: str, user_id: UUID) -> None:
    session.add(
        AuditLog(
            action=action,
            actor=str(user_id),
            target_type="UserAccount",
            target_id=user_id,
            details={},
        )
    )


def _create_user(
    session: Session,
    *,
    username: str,
    password: str,
    scopes: list[str],
) -> UserCreatedResponse:
    normalized_username = username.strip().casefold()
    if len(password) < 12:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Hasło musi mieć co najmniej 12 znaków.",
        )
    if not normalized_username or len(normalized_username) > 255:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Nazwa użytkownika ma nieprawidłową długość.",
        )
    normalized_scopes = sorted(set(scopes))
    if not normalized_scopes or not set(normalized_scopes).issubset(ALLOWED_SCOPES):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Podano nieobsługiwany zakres uprawnień.",
        )

    user_id = uuid4()
    secret = pyotp.random_base32()
    qr = BytesIO()
    qrcode.make(provision_totp(secret, normalized_username), image_factory=SvgPathImage).save(qr)
    user = UserAccount(
        id=user_id,
        username=normalized_username,
        password_hash=hash_password(password),
        totp_secret_ciphertext=seal_totp(secret, user_id),
        scopes=normalized_scopes,
    )
    session.add(user)
    try:
        session.flush()
    except IntegrityError as error:
        session.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Konto o tej nazwie już istnieje.",
        ) from error
    except SQLAlchemyError as error:
        session.rollback()
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Nie można zapisać konta w bazie.",
        ) from error

    return UserCreatedResponse(
        user_id=user_id,
        username=normalized_username,
        scopes=normalized_scopes,
        totp_secret=secret,
        totp_qr=base64.b64encode(qr.getvalue()).decode("ascii"),
    )


@router.post("/bootstrap", response_model=UserCreatedResponse, status_code=201)
def bootstrap_first_admin(
    request: UserCreateRequest,
    session: DbSession,
    bootstrap_header: Annotated[str | None, Header(alias="X-Bootstrap-Token")] = None,
) -> UserCreatedResponse:
    """Tworzy pierwsze konto administratora."""
    configured_token = settings.bootstrap_token
    if configured_token is None or not configured_token.get_secret_value():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Bootstrap konta jest wyłączony.",
        )
    if bootstrap_header is None or not hmac.compare_digest(
        bootstrap_header.encode("utf-8"),
        configured_token.get_secret_value().encode("utf-8"),
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Niepoprawny token bootstrap.",
        )

    try:
        session.add(BootstrapState(key="initial-admin"))
        session.flush()
    except IntegrityError as error:
        session.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Bootstrap jest dostępny wyłącznie przed utworzeniem kont.",
        ) from error

    account_count = session.scalar(select(func.count(UserAccount.id))) or 0
    if account_count:
        session.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Bootstrap jest dostępny wyłącznie przed utworzeniem kont.",
        )
    # Zakresy wejściowe są ignorowane: pierwsze konto otrzymuje stały zestaw admina.
    result = _create_user(
        session,
        username=request.username,
        password=request.password.get_secret_value(),
        scopes=sorted(ALLOWED_SCOPES),
    )
    _audit_auth_event(session, "auth.admin_bootstrapped", result.user_id)
    try:
        session.commit()
    except SQLAlchemyError as error:
        session.rollback()
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Nie można zakończyć bootstrapu konta.",
        ) from error
    return result


@router.post("/login", response_model=TokenResponse)
def login(request: LoginRequest, session: DbSession) -> TokenResponse:
    """Weryfikuje hasło i kod TOTP przed wystawieniem tokenu."""
    username = request.username.strip().casefold()
    user = session.scalar(
        select(UserAccount).where(UserAccount.username == username)
    )
    generic_error = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Nieprawidłowe dane uwierzytelniające.",
        headers={"WWW-Authenticate": "Bearer"},
    )
    if (
        user is None or not user.enabled
        or not verify_password(request.password.get_secret_value(), user.password_hash)
        or not consume_totp(session, user.id, user.totp_secret_ciphertext, request.totp_code)
    ):
        raise generic_error

    token = create_access_token(user_id=str(user.id), scopes=user.scopes)
    _audit_auth_event(session, "auth.login_succeeded", user.id)
    try:
        session.commit()
    except SQLAlchemyError as error:
        session.rollback()
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Nie można zapisać wpisu audytowego.",
        ) from error
    return TokenResponse(
        access_token=token,
        expires_in=settings.jwt_access_token_minutes * 60,
    )


@router.post("/register", response_model=UserCreatedResponse, status_code=201)
def register_user(
    request: UserCreateRequest,
    session: DbSession,
) -> UserCreatedResponse:
    """Rejestruje zwykłe konto z domyślnymi zakresami."""
    result = _create_user(
        session,
        username=request.username,
        password=request.password.get_secret_value(),
        scopes=sorted(DEFAULT_USER_SCOPES),
    )
    _audit_auth_event(session, "auth.user_registered", result.user_id)
    try:
        session.commit()
    except SQLAlchemyError as error:
        session.rollback()
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Nie można zapisać konta.",
        ) from error
    return result


@router.post("/users", response_model=UserCreatedResponse, status_code=201)
def create_user(
    request: UserCreateRequest,
    session: DbSession,
    principal: AuthenticatedPrincipal = Depends(require_scopes("users:write")),
) -> UserCreatedResponse:
    """Tworzy konto użytkownika."""
    result = _create_user(
        session,
        username=request.username,
        password=request.password.get_secret_value(),
        scopes=request.scopes,
    )
    _audit_auth_event(session, "auth.user_created", result.user_id)
    try:
        session.commit()
    except SQLAlchemyError as error:
        session.rollback()
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Nie można zapisać wpisu audytowego konta.",
        ) from error
    return result
