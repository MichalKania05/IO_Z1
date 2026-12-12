"""Endpointy odczytu i zapisu reguł pseudonimizacji."""

from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.auth.dependencies import get_current_principal, require_scopes
from app.auth.security import AuthenticatedPrincipal
from app.config import MAX_RETENTION_SECONDS, MIN_RETENTION_SECONDS
from app.database import get_db
from app.models import AuditLog, ConfigRule, PseudonymizationCategory

router = APIRouter(prefix="/config/rules", tags=["konfiguracja"])
DbSession = Annotated[Session, Depends(get_db)]


class ConfigRuleInput(BaseModel):
    """Reguła kategorii danych i jej okres retencji."""

    name: str = Field(min_length=1, max_length=120)
    category: PseudonymizationCategory
    retention_seconds: int = Field(
        ge=MIN_RETENTION_SECONDS,
        le=MAX_RETENTION_SECONDS,
    )
    enabled: bool = True


class ConfigRuleResponse(BaseModel):
    """Publiczny widok reguły konfiguracji."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    category: PseudonymizationCategory
    retention_seconds: int
    enabled: bool
    created_at: datetime
    updated_at: datetime


def _record_change(session: Session, actor_id: str, action: str, rule_id: UUID) -> None:
    session.add(
        AuditLog(
            action=action,
            actor=actor_id,
            target_type="ConfigRule",
            target_id=rule_id,
            details={},
        )
    )


@router.get("", response_model=list[ConfigRuleResponse])
def list_rules(
    session: DbSession,
    principal: AuthenticatedPrincipal = Depends(get_current_principal),
) -> list[ConfigRule]:
    """Zwraca reguły systemu, od najnowszej."""
    return list(
        session.scalars(
            select(ConfigRule).order_by(ConfigRule.created_at.desc())
        ).all()
    )


@router.post("", response_model=ConfigRuleResponse, status_code=201)
def create_rule(
    request: ConfigRuleInput,
    session: DbSession,
    principal: AuthenticatedPrincipal = Depends(require_scopes("config:write")),
) -> ConfigRule:
    """Dodaje regułę z retencją ograniczoną do 5 sekund–7 dni."""
    rule = ConfigRule(
        name=request.name.strip(),
        category=request.category,
        retention_seconds=request.retention_seconds,
        enabled=request.enabled,
    )
    if not rule.name:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Nazwa reguły nie może być pusta.",
        )
    session.add(rule)
    try:
        session.flush()
        _record_change(session, principal.subject, "config_rule.created", rule.id)
        session.commit()
        session.refresh(rule)
    except SQLAlchemyError as error:
        session.rollback()
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Nie można zapisać reguły.",
        ) from error
    return rule


@router.put("/{rule_id}", response_model=ConfigRuleResponse)
def update_rule(
    rule_id: UUID,
    request: ConfigRuleInput,
    session: DbSession,
    principal: AuthenticatedPrincipal = Depends(require_scopes("config:write")),
) -> ConfigRule:
    """Aktualizuje istniejącą regułę."""
    rule = session.get(ConfigRule, rule_id)
    if rule is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Nie znaleziono reguły.",
        )
    name = request.name.strip()
    if not name:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Nazwa reguły nie może być pusta.",
        )
    rule.name = name
    rule.category = request.category
    rule.retention_seconds = request.retention_seconds
    rule.enabled = request.enabled
    try:
        _record_change(session, principal.subject, "config_rule.updated", rule.id)
        session.commit()
        session.refresh(rule)
    except SQLAlchemyError as error:
        session.rollback()
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Nie można zaktualizować reguły.",
        ) from error
    return rule


@router.delete(
    "/{rule_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
)
def delete_rule(
    rule_id: UUID,
    session: DbSession,
    principal: AuthenticatedPrincipal = Depends(require_scopes("config:write")),
) -> Response:
    """Usuwa regułę i zapisuje zdarzenie audytowe."""
    rule = session.get(ConfigRule, rule_id)
    if rule is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Nie znaleziono reguły.",
        )

    session.delete(rule)
    _record_change(session, principal.subject, "config_rule.deleted", rule_id)
    try:
        session.commit()
    except SQLAlchemyError as error:
        session.rollback()
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Nie można usunąć reguły.",
        ) from error
    return Response(status_code=status.HTTP_204_NO_CONTENT)
