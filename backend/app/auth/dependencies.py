"""Zależności FastAPI do weryfikacji tożsamości i zakresów uprawnień."""

from collections.abc import Callable

import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.auth.security import AuthenticatedPrincipal
from app.config import settings

_bearer_scheme = HTTPBearer(auto_error=False)


def get_current_principal(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer_scheme),
) -> AuthenticatedPrincipal:
    """Weryfikuje podpis i ważność tokenu dostępu."""
    unauthorized = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Brak poprawnego tokenu dostępu.",
        headers={"WWW-Authenticate": "Bearer"},
    )
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise unauthorized

    try:
        claims = jwt.decode(
            credentials.credentials,
            settings.jwt_secret_key.get_secret_value(),
            algorithms=["HS256"],
            audience=settings.jwt_audience,
            issuer=settings.jwt_issuer,
            options={
                "require": [
                    "sub",
                    "scope",
                    "iat",
                    "exp",
                    "jti",
                ]
            },
        )
    except jwt.InvalidTokenError as error:
        raise unauthorized from error

    subject = claims.get("sub")
    scope_claim = claims.get("scope")
    token_id = claims.get("jti")
    if (
        not isinstance(subject, str)
        or not subject
        or not isinstance(scope_claim, str)
        or not isinstance(token_id, str)
        or not token_id
        or claims.get("amr") != ["pwd", "otp"]
    ):
        raise unauthorized

    return AuthenticatedPrincipal(
        subject=subject,
        scopes=frozenset(scope_claim.split()),
        token_id=token_id,
    )


def require_scopes(*required_scopes: str) -> Callable[..., AuthenticatedPrincipal]:
    """Tworzy zależność wymagającą wszystkich wskazanych uprawnień."""
    if not required_scopes or any(
        not scope or any(character.isspace() for character in scope)
        for scope in required_scopes
    ):
        raise ValueError("Należy podać co najmniej jeden niepusty zakres.")

    def dependency(
        principal: AuthenticatedPrincipal = Depends(get_current_principal),
    ) -> AuthenticatedPrincipal:
        missing_scopes = set(required_scopes) - principal.scopes
        if missing_scopes:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Brak wymaganych uprawnień.",
            )
        return principal

    return dependency
