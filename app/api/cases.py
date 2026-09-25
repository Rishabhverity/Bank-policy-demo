"""Case list, detail, and workflow endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app import access
from app.api.deps import get_request_id, require_api_user
from app.api.errors import error_response
from app.api.serializers import case_payload
from app.auth import SessionUser
from app.db import get_db
from app.services import cases as case_service

router = APIRouter(tags=["cases"])


class DecisionBody(BaseModel):
    note: str = ""


class TransitionBody(BaseModel):
    status: str = Field(min_length=1)


class NoteBody(BaseModel):
    note: str = Field(min_length=1)


@router.get("/cases")
def list_cases(
    status: str = "",
    type: str = Query("", alias="type"),
    user: SessionUser = Depends(require_api_user),
    db: Session = Depends(get_db),
):
    cases = access.list_cases(db, user, status=status or None, kind=type or None)
    return {"items": [case_payload(row) for row in cases], "count": len(cases)}


@router.get("/cases/{case_id}")
def get_case(
    request: Request,
    case_id: str,
    user: SessionUser = Depends(require_api_user),
    db: Session = Depends(get_db),
):
    case = access.visible_case(db, user, case_id.upper())
    if case is None:
        return error_response(
            request, code="NOT_FOUND", message=f"Case {case_id.upper()} was not found.", status_code=404
        )
    return case_payload(case)


@router.post("/cases/{case_id}/approve")
def approve_case(
    request: Request,
    case_id: str,
    body: DecisionBody,
    user: SessionUser = Depends(require_api_user),
    db: Session = Depends(get_db),
    rid: str = Depends(get_request_id),
):
    case = access.visible_case(db, user, case_id.upper())
    if case is None:
        return error_response(
            request, code="NOT_FOUND", message=f"Case {case_id.upper()} was not found.", status_code=404
        )
    case_service.decide_case(db, user, case, approved=True, note=body.note, request_id=rid)
    return case_payload(case)


@router.post("/cases/{case_id}/reject")
def reject_case(
    request: Request,
    case_id: str,
    body: DecisionBody,
    user: SessionUser = Depends(require_api_user),
    db: Session = Depends(get_db),
    rid: str = Depends(get_request_id),
):
    case = access.visible_case(db, user, case_id.upper())
    if case is None:
        return error_response(
            request, code="NOT_FOUND", message=f"Case {case_id.upper()} was not found.", status_code=404
        )
    case_service.decide_case(db, user, case, approved=False, note=body.note, request_id=rid)
    return case_payload(case)


@router.post("/cases/{case_id}/transition")
def transition_case(
    request: Request,
    case_id: str,
    body: TransitionBody,
    user: SessionUser = Depends(require_api_user),
    db: Session = Depends(get_db),
    rid: str = Depends(get_request_id),
):
    case = access.visible_case(db, user, case_id.upper())
    if case is None:
        return error_response(
            request, code="NOT_FOUND", message=f"Case {case_id.upper()} was not found.", status_code=404
        )
    case_service.transition_case(db, user, case, status=body.status, request_id=rid)
    return case_payload(case)


@router.post("/cases/{case_id}/notes")
def add_note(
    request: Request,
    case_id: str,
    body: NoteBody,
    user: SessionUser = Depends(require_api_user),
    db: Session = Depends(get_db),
    rid: str = Depends(get_request_id),
):
    case = access.visible_case(db, user, case_id.upper())
    if case is None:
        return error_response(
            request, code="NOT_FOUND", message=f"Case {case_id.upper()} was not found.", status_code=404
        )
    case_service.add_case_note(db, user, case, note=body.note, request_id=rid)
    return case_payload(case)
