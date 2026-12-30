"""Agent Mode tool registry — maps onto Phase A services + Policy RAG."""

from __future__ import annotations

from typing import Any, Callable

from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app import access
from app.auth import SessionUser
from app.rag.generate import generate_answer
from app.rag.retrieve import retrieve as rag_retrieve
from app.services import notifications as notification_service
from app.services import transfers as transfer_service
from app.services.errors import ServiceError

ToolFn = Callable[..., dict[str, Any]]


class SearchTransactionsArgs(BaseModel):
    customer_id: str = ""
    reference: str = ""
    status: str = ""
    kind: str = ""
    min_amount: int | None = None
    max_amount: int | None = None


class GetPolicyArgs(BaseModel):
    question: str = ""
    policy_id: str = ""


class CheckRecoveryArgs(BaseModel):
    transfer_id: str = Field(min_length=1)


class RaiseRecoveryArgs(BaseModel):
    transfer_id: str = Field(min_length=1)
    check_id: str = Field(min_length=1)
    notes: str = ""


class SendNotificationArgs(BaseModel):
    template_id: str = Field(min_length=1)
    customer_id: str = Field(min_length=1)
    case_id: str = ""
    transfer_id: str = ""


TOOL_SCHEMAS: dict[str, type[BaseModel]] = {
    "search_transactions": SearchTransactionsArgs,
    "get_policy": GetPolicyArgs,
    "check_recovery_eligibility": CheckRecoveryArgs,
    "raise_recovery_request": RaiseRecoveryArgs,
    "send_notification": SendNotificationArgs,
}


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
    question: str = "",
    policy_id: str = "",
    request_id: str = "tool-get-policy",
) -> dict[str, Any]:
    """Read-only Policy RAG tool. Prefer question; policy_id scopes retrieval."""
    text = (question or "").strip()
    pid = (policy_id or "").strip().upper()
    if not text and not pid:
        raise ServiceError(
            "POLICY_QUERY_REQUIRED",
            "get_policy requires question or policy_id.",
            status_code=422,
        )
    if not text:
        text = f"What does approved policy {pid} say?"

    if pid and not question:
        chunks, trace = rag_retrieve(db, user, text, policy_id=pid, top_k=3)
        if not chunks:
            # Fall back to direct approved current version for agent plans.
            version = access.current_policy_version(db, user, pid)
            if version is None:
                raise ServiceError(
                    "NOT_FOUND", f"Policy {pid} was not found.", status_code=404
                )
            return {
                "policy_id": version.policy_id,
                "version": version.version,
                "title": version.title,
                "body": version.body,
                "approval_status": version.approval_status,
                "is_current": version.is_current,
                "citations": [version.policy_id],
                "retrieval": trace.model_dump(),
            }
        top = chunks[0]
        return {
            "policy_id": top.policy_id,
            "version": top.policy_version,
            "title": f"Policy {top.policy_id}",
            "body": top.body,
            "approval_status": "Approved",
            "is_current": True,
            "citations": list({c.policy_id for c in chunks}),
            "evidence": [
                {
                    "chunk_id": c.chunk_id,
                    "policy_id": c.policy_id,
                    "score": c.score,
                    "body": c.body,
                }
                for c in chunks
            ],
            "retrieval": trace.model_dump(),
        }

    chunks, trace = rag_retrieve(db, user, text, policy_id=pid or None)
    answer, gen_trace = generate_answer(text, chunks)
    return {
        "answer": answer.answer,
        "citations": list(answer.citations),
        "insufficient_evidence": answer.insufficient_evidence,
        "evidence": [
            {
                "chunk_id": c.chunk_id,
                "policy_id": c.policy_id,
                "score": c.score,
                "body": c.body,
            }
            for c in chunks
        ],
        "retrieval": trace.model_dump(),
        "finish_reason": gen_trace["finish_reason"],
        "policy_id": (answer.citations[0] if answer.citations else pid or ""),
        "version": chunks[0].policy_version if chunks else "",
        "title": "Policy RAG answer",
        "body": answer.answer,
        "approval_status": "Approved",
        "is_current": True,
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
        raise ServiceError(
            "NOT_FOUND", f"Transfer {transfer_id.upper()} was not found.", status_code=404
        )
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
    if not (check_id or "").strip():
        raise ServiceError(
            "ELIGIBILITY_REQUIRED",
            "raise_recovery_request requires a prior eligibility check_id.",
            status_code=422,
        )
    transfer = access.visible_transfer(db, user, transfer_id.upper())
    if transfer is None:
        raise ServiceError(
            "NOT_FOUND", f"Transfer {transfer_id.upper()} was not found.", status_code=404
        )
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


def validate_tool_args(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    schema = TOOL_SCHEMAS.get(name)
    if schema is None:
        raise ServiceError("UNKNOWN_TOOL", f"Tool {name} is not registered.", status_code=404)
    # Strip request_id from schema validation; injected by caller.
    clean = {k: v for k, v in arguments.items() if k != "request_id"}
    try:
        return schema.model_validate(clean).model_dump()
    except Exception as exc:
        raise ServiceError(
            "INVALID_TOOL_ARGS",
            f"Tool {name} received invalid arguments: {exc}",
            status_code=422,
        ) from exc


def call_tool(name: str, db: Session, user: SessionUser, arguments: dict[str, Any]) -> dict[str, Any]:
    fn = REGISTRY.get(name)
    if fn is None:
        raise ServiceError("UNKNOWN_TOOL", f"Tool {name} is not registered.", status_code=404)
    request_id = arguments.get("request_id")
    validated = validate_tool_args(name, arguments)
    if request_id is not None and name in {
        "check_recovery_eligibility",
        "raise_recovery_request",
        "send_notification",
        "get_policy",
    }:
        validated["request_id"] = request_id
    return fn(db, user, **validated)
