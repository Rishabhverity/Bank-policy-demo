"""Agent Mode tool registry — maps one-to-one onto Phase A services."""

from __future__ import annotations

from typing import Any, Callable

from sqlalchemy.orm import Session

from app import access
from app.auth import SessionUser
from app.services import notifications as notification_service
from app.services import transfers as transfer_service
from app.services.errors import ServiceError

ToolFn = Callable[..., dict[str, Any]]


def search_transactions(
    db: Session,
    user: SessionUser,
    *,
    customer_id: str = "",
    reference: str = "",
    status: str = "",
    kind: str = "",
    min_amount: int | None = None,
    max_amount: int | None = None,
) -> dict[str, Any]:
    transfers = access.list_transfers(
        db,
        user,
        customer_id=customer_id or None,
        reference=reference or None,
        status=status or None,
        kind=kind or None,
        min_amount=min_amount,
        max_amount=max_amount,
    )
    return {
        "count": len(transfers),
        "items": [
            {
                "transfer_id": t.transfer_id,
                "customer_id": t.customer_id,
                "status": t.status,
                "type": t.type,
                "amount_minor": t.amount_minor,
                "currency": t.currency,
                "reference": t.reference,
            }
            for t in transfers
        ],
    }


def get_policy(
    db: Session,
    user: SessionUser,
    *,
    policy_id: str,
) -> dict[str, Any]:
    version = access.current_policy_version(db, user, policy_id)
    if version is None:
        raise ServiceError("NOT_FOUND", f"Policy {policy_id.upper()} was not found.", status_code=404)
    return {
        "policy_id": version.policy_id,
        "version": version.version,
        "title": version.title,
        "body": version.body,
        "approval_status": version.approval_status,
        "is_current": version.is_current,
    }


def check_recovery_eligibility(
    db: Session,
    user: SessionUser,
    *,
    transfer_id: str,
    request_id: str,
) -> dict[str, Any]:
    transfer = access.visible_transfer(db, user, transfer_id.upper())
    if transfer is None:
        raise ServiceError("NOT_FOUND", f"Transfer {transfer_id.upper()} was not found.", status_code=404)
    if transfer.fraud_flag:
        raise ServiceError(
            "FRAUD_FLAGGED",
            "This transfer is flagged as suspected fraud, so recovery is disabled.",
            status_code=422,
            policy_refs=["P05"],
        )
    check, eligibility = transfer_service.create_eligibility_check(
        db, user, transfer, request_id=request_id
    )
    return {
        "check_id": check.check_id,
        "transfer_id": check.transfer_id,
        "result": check.result,
        "eligible": eligibility.eligible,
        "reason_codes": list(check.reason_codes or []),
        "valid_until": check.valid_until.isoformat(),
    }


def raise_recovery_request(
    db: Session,
    user: SessionUser,
    *,
    transfer_id: str,
    check_id: str,
    notes: str = "",
    request_id: str,
) -> dict[str, Any]:
    transfer = access.visible_transfer(db, user, transfer_id.upper())
    if transfer is None:
        raise ServiceError("NOT_FOUND", f"Transfer {transfer_id.upper()} was not found.", status_code=404)
    case = transfer_service.raise_recovery_case(
        db, user, transfer, check_id=check_id, notes=notes, request_id=request_id
    )
    return {
        "case_id": case.case_id,
        "transfer_id": case.transfer_id,
        "status": case.status,
        "type": case.type,
    }


def send_notification(
    db: Session,
    user: SessionUser,
    *,
    template_id: str,
    customer_id: str,
    case_id: str = "",
    transfer_id: str = "",
    request_id: str,
) -> dict[str, Any]:
    notification = notification_service.queue_notification(
        db,
        user,
        template_id=template_id,
        customer_id=customer_id,
        case_id=case_id,
        transfer_id=transfer_id,
        request_id=request_id,
    )
    return {
        "notification_id": notification.notification_id,
        "template_id": notification.template_id,
        "customer_id": notification.customer_id,
        "delivery_status": notification.delivery_status,
    }


READ_TOOLS = frozenset({"search_transactions", "get_policy", "check_recovery_eligibility"})
WRITE_TOOLS = frozenset({"raise_recovery_request", "send_notification"})

REGISTRY: dict[str, ToolFn] = {
    "search_transactions": search_transactions,
    "get_policy": get_policy,
    "check_recovery_eligibility": check_recovery_eligibility,
    "raise_recovery_request": raise_recovery_request,
    "send_notification": send_notification,
}


def call_tool(name: str, db: Session, user: SessionUser, arguments: dict[str, Any]) -> dict[str, Any]:
    fn = REGISTRY.get(name)
    if fn is None:
        raise ServiceError("UNKNOWN_TOOL", f"Tool {name} is not registered.", status_code=404)
    return fn(db, user, **arguments)
