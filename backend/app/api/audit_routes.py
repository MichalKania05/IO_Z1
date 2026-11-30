"""Odczyt paginowanego dziennika audytowego."""

from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth.dependencies import require_scopes
from app.auth.security import AuthenticatedPrincipal
from app.database import get_db
from app.models import AuditLog

router = APIRouter(prefix="/audit", tags=["audyt"])
DbSession = Annotated[Session, Depends(get_db)]


class AuditLogResponse(BaseModel):
    """Publiczny wpis audytu bez dodatkowych danych o payloadzie."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    action: str
    actor: str | None
    target_type: str | None
    target_id: UUID | None
    details: dict[str, object] | None
    created_at: datetime


@router.get("", response_model=list[AuditLogResponse])
def list_audit_logs(
    session: DbSession,
    limit: int = Query(default=100, ge=1, le=500),
    before: datetime | None = None,
    principal: AuthenticatedPrincipal = Depends(require_scopes("audit:read")),
) -> list[AuditLog]:
    """Zwraca ostatnie wpisy; zwykły użytkownik widzi wyłącznie własne."""
    statement = select(AuditLog).order_by(
        AuditLog.created_at.desc(),
        AuditLog.id.desc(),
    )
    if not principal.has_scope("stats:read:any"):
        statement = statement.where(AuditLog.actor == principal.subject)
    if before is not None:
        statement = statement.where(AuditLog.created_at < before)
    return list(session.scalars(statement.limit(limit)).all())
