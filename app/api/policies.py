"""Policy library endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.orm import Session

from app import access
from app.api.deps import require_api_user
from app.api.errors import error_response
from app.api.serializers import policy_version_payload
from app.auth import SessionUser
from app.db import get_db

router = APIRouter(tags=["policies"])


@router.get("/policies")
def list_policies(
    show_all: bool = Query(False),
    user: SessionUser = Depends(require_api_user),
    db: Session = Depends(get_db),
):
    versions = access.list_policy_versions(db, user, show_all=bool(show_all and user.is_team_lead))
    return {"items": [policy_version_payload(row) for row in versions], "count": len(versions)}


@router.get("/policies/{policy_id}")
def get_policy(
    request: Request,
    policy_id: str,
    version: str = "",
    show_all: bool = Query(False),
    user: SessionUser = Depends(require_api_user),
    db: Session = Depends(get_db),
):
    selected = access.policy_version_by_id(
        db,
        user,
        policy_id,
        version or None,
        show_all=bool(show_all and user.is_team_lead),
    )
    if selected is None:
        return error_response(
            request,
            code="NOT_FOUND",
            message=f"Policy {policy_id.upper()} was not found.",
            status_code=404,
        )
    return policy_version_payload(selected)


@router.get("/policies/{policy_id}/versions")
def list_policy_versions(
    request: Request,
    policy_id: str,
    show_all: bool = Query(False),
    user: SessionUser = Depends(require_api_user),
    db: Session = Depends(get_db),
):
    versions = [
        row
        for row in access.list_policy_versions(db, user, show_all=bool(show_all and user.is_team_lead))
        if row.policy_id == policy_id.upper()
    ]
    if not versions:
        return error_response(
            request,
            code="NOT_FOUND",
            message=f"Policy {policy_id.upper()} was not found.",
            status_code=404,
        )
    return {"items": [policy_version_payload(row) for row in versions], "count": len(versions)}
