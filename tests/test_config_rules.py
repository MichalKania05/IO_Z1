"""Testy usuwania reguł konfiguracji."""

from uuid import uuid4

import pytest
from fastapi import HTTPException, Response
from sqlalchemy import select

from app.api.config_routes import delete_rule
from app.auth.security import AuthenticatedPrincipal
from app.models import AuditLog, ConfigRule, PseudonymizationCategory


def test_delete_rule_removes_it_and_writes_audit_entry(session_factory) -> None:
    principal = AuthenticatedPrincipal(
        subject="admin-user",
        scopes=frozenset({"config:write"}),
        token_id="test-token",
    )
    with session_factory() as session:
        rule = ConfigRule(
            name="Reguła FACE",
            category=PseudonymizationCategory.FACE,
            retention_seconds=300,
            enabled=True,
        )
        session.add(rule)
        session.commit()
        rule_id = rule.id

        response = delete_rule(rule_id, session, principal)

        assert isinstance(response, Response)
        assert response.status_code == 204
        assert session.get(ConfigRule, rule_id) is None
        audit = session.scalar(
            select(AuditLog).where(AuditLog.action == "config_rule.deleted")
        )
        assert audit is not None
        assert audit.actor == principal.subject
        assert audit.target_id == rule_id


def test_delete_missing_rule_returns_not_found(session_factory) -> None:
    principal = AuthenticatedPrincipal(
        subject="admin-user",
        scopes=frozenset({"config:write"}),
        token_id="test-token",
    )
    with session_factory() as session, pytest.raises(HTTPException) as error:
        delete_rule(uuid4(), session, principal)

    assert error.value.status_code == 404
