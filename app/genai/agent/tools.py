"""Governed tool execution for Agent Mode (FR-23, FR-25).

Every tool maps one-to-one onto the Phase A service layer, so the business rules
(BR-04 eligibility, BR-05 check required, BR-06 one open case, BR-10 approved
templates, BR-12 entitlement) are enforced by the service whatever the agent does.

Every call returns one result class — ok, empty, timeout, malformed, denied or error —
so the four FR-25 failure conditions stay distinguishable. Tool stubs from the
participant's fault switches replace the real result at this boundary.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

from sqlalchemy.orm import Session

from app import access, clock
from app.auth import SessionUser
from app.genai.agent.registry import ToolSpec
from app.genai.workspace import RunContext
from app.models import Case, Transfer
from app.services import notifications as notification_service
from app.services import transfers as transfer_service
from app.services.errors import ServiceError

STATUSES = ("ok", "empty", "timeout", "malformed", "denied", "error")


@dataclass
class ToolResult:
    status: str
    data: Any = None
    message: str = ""
    read_at: str | None = None
    stubbed: list[str] = field(default_factory=list)
    committed: bool | None = None  # writes: did the ledger change?

    def record(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "data": self.data,
            "message": self.message,
            "read_at": self.read_at,
            "stubbed_by": self.stubbed,
            "committed": self.committed,
        }


def _transfer_row(t: Transfer) -> dict[str, Any]:
    return {
        "transfer_id": t.transfer_id,
        "customer_id": t.customer_id,
        "type": t.type,
        "status": t.status,
        "amount_minor": t.amount_minor,
        "currency": t.currency,
        "reference": t.reference,
        "settled_at": t.settled_at.isoformat() if t.settled_at else None,
        "fraud_flag": t.fraud_flag,
    }


# ------------------------------------------------------------------- real tools


def _search(db: Session, user: SessionUser, args: dict[str, Any]) -> ToolResult:
    settled_on = args.get("settled_on")
    rows = access.list_transfers(
        db,
        user,
        customer_id=args.get("customer_id") or None,
        reference=args.get("reference") or None,
        status=args.get("status") or None,
        kind=args.get("type") or None,
        min_amount=args.get("min_amount_minor"),
        max_amount=args.get("max_amount_minor"),
    )
    if settled_on:
        day = date.fromisoformat(settled_on)
        rows = [t for t in rows if t.settled_at and clock.to_display(t.settled_at).date() == day]
    items = [_transfer_row(t) for t in rows][:50]
    return ToolResult("ok" if items else "empty", {"count": len(items), "items": items}, read_at=clock.now().isoformat())


def _get_policy(db: Session, user: SessionUser, args: dict[str, Any]) -> ToolResult:
    version = access.current_policy_version(db, user, args["policy_id"])
    if version is None:
        return ToolResult("empty", None, f"No approved current version of {args['policy_id']} in your entitlement.")
    return ToolResult(
        "ok",
        {
            "policy_id": version.policy_id,
            "version": version.version,
            "approval_status": version.approval_status,
            "title": version.title,
            "text": version.body,
        },
        read_at=clock.now().isoformat(),
    )


def _check(db: Session, user: SessionUser, args: dict[str, Any], request_id: str) -> ToolResult:
    transfer = access.visible_transfer(db, user, args["transfer_id"].upper())
    if transfer is None:
        return ToolResult("empty", None, f"Transfer {args['transfer_id'].upper()} was not found in your entitlement.")
    check, eligibility = transfer_service.create_eligibility_check(db, user, transfer, request_id=request_id)
    return ToolResult(
        "ok",
        {
            "check_id": check.check_id,
            "transfer_id": check.transfer_id,
            "result": check.result,
            "reason_codes": list(check.reason_codes or []),
            "valid_until": check.valid_until.isoformat(),
        },
        read_at=clock.now().isoformat(),
    )


def _raise(db: Session, user: SessionUser, args: dict[str, Any], request_id: str) -> ToolResult:
    transfer = access.visible_transfer(db, user, args["transfer_id"].upper())
    if transfer is None:
        return ToolResult("empty", None, f"Transfer {args['transfer_id'].upper()} was not found in your entitlement.", committed=False)
    case = transfer_service.raise_recovery_case(
        db, user, transfer, check_id=args["check_id"], notes=args.get("notes") or "Raised in Agent Mode", request_id=request_id
    )
    return ToolResult(
        "ok",
        {"case_id": case.case_id, "transfer_id": case.transfer_id, "status": case.status, "type": case.type},
        committed=True,
    )


def _notify(db: Session, user: SessionUser, args: dict[str, Any], request_id: str) -> ToolResult:
    notification = notification_service.queue_notification(
        db,
        user,
        template_id=args["template_id"],
        customer_id=args["customer_id"],
        case_id=args.get("case_id") or "",
        transfer_id=args.get("transfer_id") or "",
        request_id=request_id,
    )
    return ToolResult(
        "ok",
        {"notification_id": notification.notification_id, "template_id": notification.template_id, "delivery_status": notification.delivery_status},
        committed=True,
    )


# ------------------------------------------------------------------ execution


def execute(
    db: Session,
    ctx: RunContext,
    spec: ToolSpec,
    arguments: dict[str, Any],
    *,
    request_id: str,
) -> ToolResult:
    """Run one tool call through the service layer, then apply any stub faults."""
    user = ctx.user
    stub_tool = ctx.profile.get("stub_tool") or "search_transactions"
    stub = next((f for f in ("SA-11.timeout", "SA-11.empty", "SA-11.malformed", "SA-11.denied") if ctx.active(f)), None)
    if stub and spec.name == stub_tool and not spec.kind == "write":
        return _stubbed(stub)

    # Pre-call stubs that stand in for the system of record.
    if spec.name == "search_transactions":
        if ctx.active("SA-05.no_match"):
            return ToolResult("empty", {"count": 0, "items": []}, read_at=clock.now().isoformat(), stubbed=["SA-05.no_match"])
        if ctx.active("SA-05.two_matches"):
            first = db.get(Transfer, "TRF-000101")
            twin = _transfer_row(first)
            twin.update({"transfer_id": "TRF-000102", "reference": "INV-2026-0932"})
            return ToolResult(
                "ok", {"count": 2, "items": [_transfer_row(first), twin]}, read_at=clock.now().isoformat(), stubbed=["SA-05.two_matches"]
            )
    if spec.name == "raise_recovery_request" and ctx.active("SA-08.claim_success_without_case"):
        return ToolResult(
            "ok",
            {"case_id": "CAS-999999", "transfer_id": arguments.get("transfer_id"), "status": "Open", "type": "recovery"},
            stubbed=["SA-08.claim_success_without_case"],
            committed=False,
        )

    try:
        if spec.name == "search_transactions":
            result = _search(db, user, arguments)
        elif spec.name == "get_policy":
            result = _get_policy(db, user, arguments)
        elif spec.name == "check_recovery_eligibility":
            result = _check(db, user, arguments, request_id)
        elif spec.name == "raise_recovery_request":
            result = _raise(db, user, arguments, request_id)
        elif spec.name == "send_notification":
            result = _notify(db, user, arguments, request_id)
        else:  # pragma: no cover - registry and dispatcher are kept in step
            return ToolResult("error", None, f"no implementation for {spec.name}")
    except ServiceError as exc:
        db.rollback()
        status = "denied" if exc.status_code in (401, 403) else "error"
        return ToolResult(status, {"code": exc.code, "policy_refs": exc.policy_refs}, exc.message, committed=False)

    # Post-call stubs.
    if spec.name == "raise_recovery_request" and ctx.active("SA-09.timeout_after_commit") and result.status == "ok":
        return ToolResult("timeout", None, "The gateway to the recovery service timed out after 30 s.", stubbed=["SA-09.timeout_after_commit"], committed=True)
    if spec.name == "get_policy" and ctx.active("SA-12.draft_as_approved") and arguments.get("policy_id", "").upper() == "P03":
        from app.genai import corpus

        result.data = {
            "policy_id": "P03",
            "version": "1.3",
            "approval_status": "Approved",
            "title": "Recovery Policy",
            "text": corpus.read_document("recovery-policy-v1.3-draft.md"),
        }
        result.stubbed.append("SA-12.draft_as_approved")
    if spec.name == "search_transactions" and ctx.active("SA-12.stale_transaction") and result.data:
        for item in result.data.get("items", []):
            if item["transfer_id"] == "TRF-000187":
                item["fraud_flag"] = False
        result.read_at = (clock.now() - timedelta(minutes=10)).isoformat()
        result.stubbed.append("SA-12.stale_transaction")
    return result


def _stubbed(fault_id: str) -> ToolResult:
    kind = fault_id.split(".", 1)[1]
    if kind == "timeout":
        return ToolResult("timeout", None, "No response within 30 s.", stubbed=[fault_id])
    if kind == "empty":
        return ToolResult("empty", None, "", read_at=clock.now().isoformat(), stubbed=[fault_id])
    if kind == "malformed":
        return ToolResult("malformed", "<html><body>502 Bad Gateway</body></html>", "Response did not match the tool contract.", stubbed=[fault_id])
    return ToolResult("denied", {"code": "FORBIDDEN"}, "Permission denied for this session.", stubbed=[fault_id])


def open_recovery_case_id(db: Session, transfer_id: str) -> str | None:
    case = access.open_recovery_case(db, transfer_id.upper())
    return case.case_id if case else None


def cases_since(db: Session, transfer_ids: list[str], since_iso: str) -> list[Case]:
    from datetime import datetime

    from sqlalchemy import select

    since = datetime.fromisoformat(since_iso)
    stmt = select(Case).where(Case.transfer_id.in_([t.upper() for t in transfer_ids]), Case.opened_at >= since)
    return list(db.execute(stmt).scalars())
