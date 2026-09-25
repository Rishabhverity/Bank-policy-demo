"""Audit log endpoint (team lead only)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app import access
from app.api.deps import require_team_lead
from app.api.serializers import audit_payload
from app.auth import SessionUser
from app.db import get_db

router = APIRouter(tags=["audit"])


@router.get("/audit")
def list_audit(
    entity: str = "",
    actor: str = "",
    entity_id: str = "",
    user: SessionUser = Depends(require_team_lead),
    db: Session = Depends(get_db),
):
    entries = access.list_audit_entries(
        db,
        entity=entity or None,
        actor=actor or None,
        entity_id=entity_id or None,
    )
    return {"items": [audit_payload(row) for row in entries], "count": len(entries)}
