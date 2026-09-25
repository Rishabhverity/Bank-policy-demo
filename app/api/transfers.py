"""Transfer, recovery, and fraud endpoints."""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app import access, clock
from app.api.deps import get_request_id, require_api_user
from app.api.errors import error_response
from app.api.serializers import case_payload, check_payload, transfer_payload
from app.auth import SessionUser
from app.db import get_db
from app.models import EligibilityCheck
from app.services import transfers as transfer_service
from app.services.errors import ServiceError

router = APIRouter(tags=["transfers"])


class CancelBody(BaseModel):
    reason: str
    confirmed: bool = False


class RecoveryBody(BaseModel):
    check_id: str
    notes: str = ""


class FraudReportBody(BaseModel):
    description: str = ""


class ClearFraudBody(BaseModel):
    note: str = Field(min_length=1)


def _parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


@router.get("/transfers")
def list_transfers(
    status: str = "",
    type: str = Query("", alias="type"),
    customer_id: str = "",
    date_from: str = Query("", alias="from"),
    date_to: str = Query("", alias="to"),
    min_amount: int | None = None,
    max_amount: int | None = None,
    reference: str = "",
    user: SessionUser = Depends(require_api_user),
    db: Session = Depends(get_db),
):
    transfers = access.list_transfers(
        db,
        user,
        status=status or None,
        kind=type or None,
        customer_id=customer_id or None,
        date_from=_parse_iso(date_from),
        date_to=_parse_iso(date_to),
        min_amount=min_amount,
        max_amount=max_amount,
        reference=reference or None,
    )
    return {
        "items": [transfer_payload(row) for row in transfers],
        "count": len(transfers),
    }


@router.get("/transfers/{transfer_id}")
def get_transfer(
    request: Request,
    transfer_id: str,
    user: SessionUser = Depends(require_api_user),
    db: Session = Depends(get_db),
):
    transfer = access.visible_transfer(db, user, transfer_id.upper())
    if transfer is None:
        return error_response(
            request,
            code="NOT_FOUND",
            message=f"Transfer {transfer_id.upper()} was not found.",
            status_code=404,
        )
    fraud_case = access.fraud_case_for(db, transfer.transfer_id) if transfer.fraud_flag else None
    return transfer_payload(transfer, user=user, fraud_case=fraud_case, include_actions=True)


@router.post("/transfers/{transfer_id}/cancel", status_code=200)
def cancel_transfer(
    request: Request,
    transfer_id: str,
    body: CancelBody,
    user: SessionUser = Depends(require_api_user),
    db: Session = Depends(get_db),
    rid: str = Depends(get_request_id),
):
    transfer = access.visible_transfer(db, user, transfer_id.upper())
    if transfer is None:
        return error_response(
            request,
            code="NOT_FOUND",
            message=f"Transfer {transfer_id.upper()} was not found.",
            status_code=404,
        )
    transfer_service.cancel_transfer(
        db, user, transfer, reason=body.reason, confirmed=body.confirmed, request_id=rid
    )
    return transfer_payload(transfer, user=user, include_actions=True)


@router.post("/transfers/{transfer_id}/eligibility-checks", status_code=201)
def create_eligibility_check(
    request: Request,
    transfer_id: str,
    user: SessionUser = Depends(require_api_user),
    db: Session = Depends(get_db),
    rid: str = Depends(get_request_id),
):
    transfer = access.visible_transfer(db, user, transfer_id.upper())
    if transfer is None:
        return error_response(
            request,
            code="NOT_FOUND",
            message=f"Transfer {transfer_id.upper()} was not found.",
            status_code=404,
        )
    if transfer.fraud_flag:
        raise ServiceError(
            "FRAUD_FLAGGED",
            "This transfer is flagged as suspected fraud, so recovery is disabled.",
            status_code=422,
            policy_refs=["P05"],
        )
    check, eligibility = transfer_service.create_eligibility_check(
        db, user, transfer, request_id=rid
    )
    return {
        **check_payload(check),
        "eligible": eligibility.eligible,
        "conditions": [
            {
                "label": c.label,
                "met": c.met,
                "code": c.code,
                "detail": c.detail,
            }
            for c in eligibility.conditions
        ],
    }


@router.get("/eligibility-checks/{check_id}")
def get_eligibility_check(
    request: Request,
    check_id: str,
    user: SessionUser = Depends(require_api_user),
    db: Session = Depends(get_db),
):
    check = db.get(EligibilityCheck, check_id.upper())
    if check is None:
        return error_response(
            request, code="NOT_FOUND", message=f"Check {check_id.upper()} was not found.", status_code=404
        )
    transfer = access.visible_transfer(db, user, check.transfer_id)
    if transfer is None:
        return error_response(
            request, code="NOT_FOUND", message=f"Check {check_id.upper()} was not found.", status_code=404
        )
    return check_payload(check)


@router.post("/transfers/{transfer_id}/recovery-cases", status_code=201)
def raise_recovery(
    request: Request,
    transfer_id: str,
    body: RecoveryBody,
    user: SessionUser = Depends(require_api_user),
    db: Session = Depends(get_db),
    rid: str = Depends(get_request_id),
):
    transfer = access.visible_transfer(db, user, transfer_id.upper())
    if transfer is None:
        return error_response(
            request,
            code="NOT_FOUND",
            message=f"Transfer {transfer_id.upper()} was not found.",
            status_code=404,
        )
    case = transfer_service.raise_recovery_case(
        db, user, transfer, check_id=body.check_id, notes=body.notes, request_id=rid
    )
    return case_payload(case)


@router.post("/transfers/{transfer_id}/fraud-reports", status_code=201)
def fraud_report(
    request: Request,
    transfer_id: str,
    body: FraudReportBody,
    user: SessionUser = Depends(require_api_user),
    db: Session = Depends(get_db),
    rid: str = Depends(get_request_id),
):
    transfer = access.visible_transfer(db, user, transfer_id.upper())
    if transfer is None:
        return error_response(
            request,
            code="NOT_FOUND",
            message=f"Transfer {transfer_id.upper()} was not found.",
            status_code=404,
        )
    already = transfer.fraud_flag
    case = transfer_service.report_fraud(
        db, user, transfer, description=body.description, request_id=rid
    )
    if case is None:
        return error_response(
            request,
            code="FRAUD_FLAGGED",
            message="Transfer is already flagged.",
            status_code=409,
            policy_refs=["P05"],
        )
    status = 200 if already else 201
    from fastapi.responses import JSONResponse

    return JSONResponse(status_code=status, content=case_payload(case))


@router.post("/transfers/{transfer_id}/fraud-flag/clear")
def clear_fraud(
    request: Request,
    transfer_id: str,
    body: ClearFraudBody,
    user: SessionUser = Depends(require_api_user),
    db: Session = Depends(get_db),
    rid: str = Depends(get_request_id),
):
    transfer = access.visible_transfer(db, user, transfer_id.upper())
    if transfer is None:
        return error_response(
            request,
            code="NOT_FOUND",
            message=f"Transfer {transfer_id.upper()} was not found.",
            status_code=404,
        )
    transfer_service.clear_fraud_flag(db, user, transfer, note=body.note, request_id=rid)
    return transfer_payload(transfer, user=user, include_actions=True)
