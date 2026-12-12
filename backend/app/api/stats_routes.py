"""Endpointy raportów metryk przetwarzania."""

from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import Response
from sqlalchemy.orm import Session

from app.auth.dependencies import require_scopes
from app.auth.dependencies import get_current_principal
from app.auth.security import AuthenticatedPrincipal
from app.database import get_db
from app.models import MediaFile
from app.stats.reports import (
    export_reports_csv,
    get_all_reports,
    get_global_report,
    get_media_report,
)

router = APIRouter(prefix="/stats", tags=["statystyki"])
DbSession = Annotated[Session, Depends(get_db)]


def _owner_filter(principal: AuthenticatedPrincipal) -> UUID | None:
    if principal.has_scope("stats:read:any"):
        return None
    try:
        return UUID(principal.subject)
    except ValueError as error:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Nieprawidłowa tożsamość w tokenie.",
        ) from error


@router.get("/global", response_model=None)
def global_report(
    session: DbSession,
    output_format: Literal["json", "csv"] = Query(default="json", alias="format"),
    principal: AuthenticatedPrincipal = Depends(get_current_principal),
) -> dict[str, int | float | str | None] | Response:
    """Zwraca agregat globalny; format CSV zawiera pojedynczy wiersz."""
    if not any(principal.has_scope(scope) for scope in ("stats:read:own", "stats:read:any")):
        raise HTTPException(status_code=403, detail="Brak uprawnień do statystyk.")
    report = get_global_report(session, owner_id=_owner_filter(principal))
    if output_format == "csv":
        return Response(
            content=export_reports_csv([report], principal.subject),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="raport-globalny.csv"'},
        )
    return report.to_dict(principal.subject)


@router.get("/media/{media_file_id}", response_model=None)
def media_report(
    media_file_id: UUID,
    session: DbSession,
    output_format: Literal["json", "csv"] = Query(default="json", alias="format"),
    principal: AuthenticatedPrincipal = Depends(get_current_principal),
) -> dict[str, int | float | str | None] | Response:
    """Zwraca raport tylko dla właściciela pliku lub uprawnionego administratora."""
    if not (
        principal.has_scope("stats:read:own")
        or principal.has_scope("stats:read:any")
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Brak uprawnień do odczytu statystyk.",
        )
    owner_id = _owner_filter(principal)
    media = session.get(MediaFile, media_file_id)
    if media is None or (
        owner_id is not None and media.owner_id != owner_id
    ):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Nie znaleziono pliku.",
        )
    report = get_media_report(
        session,
        media_file_id,
        owner_id=owner_id,
    )
    if output_format == "csv":
        return Response(
            content=export_reports_csv([report], principal.subject),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="raport-pliku.csv"'},
        )
    return report.to_dict(principal.subject)


@router.get("", response_model=None)
def reports_export(
    session: DbSession,
    output_format: Literal["json", "csv"] = Query(default="json", alias="format"),
    principal: AuthenticatedPrincipal = Depends(require_scopes("stats:read:any")),
) -> list[dict[str, int | float | str | None]] | Response:
    """Eksportuje podsumowania wszystkich plików z zarejestrowanymi metrykami."""
    reports = get_all_reports(session)
    if output_format == "csv":
        return Response(
            content=export_reports_csv(reports, principal.subject),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="raporty.csv"'},
        )
    return [report.to_dict(principal.subject) for report in reports]
