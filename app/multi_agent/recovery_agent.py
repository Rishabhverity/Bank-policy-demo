"""Recovery specialist: sole writer; eligibility + optional raise."""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from app.assistant.tools import check_recovery_eligibility, raise_recovery_request
from app.auth import SessionUser
from app.multi_agent.roster import REMITS
from app.multi_agent.state import Blackboard
from app.services.errors import ServiceError


def run_recovery(
    board: Blackboard,
    db: Session,
    user: SessionUser,
    *,
    request_id: str,
) -> dict[str, Any]:
    remit = REMITS["recovery"]
    board.current_agent = "recovery"
    transfer_id = board.transfer_id
    if not transfer_id:
        board.recovery_detail = "A transfer id (TRF-…) is required before recovery can be checked."
        board.append_agent(
            role="recovery",
            label=remit.label,
            remit=remit.remit,
            summary="Recovery blocked.",
            detail=board.recovery_detail,
            tools_used=[],
            ok=False,
            error=board.recovery_detail,
        )
        return {
            "goal": board.goal,
            "transfer_id": "",
            "eligible": False,
            "check_id": "",
            "case_id": "",
            "recovery_detail": board.recovery_detail,
            "write_performed": False,
            "producing_agent": "recovery",
        }
    detail = f"check_recovery_eligibility on {transfer_id}"
    status_ok = True
    tools_used = ["check_recovery_eligibility"]
    try:
        check = check_recovery_eligibility(
            db, user, transfer_id=transfer_id, request_id=request_id
        )
        board.eligible = bool(check.get("eligible"))
        board.check_id = str(check.get("check_id") or "")
        if board.eligible:
            # Write only when goal explicitly asks to raise and compliance passed.
            if board.authorize_write and board.compliance_pass and board.check_id:
                raised = raise_recovery_request(
                    db,
                    user,
                    transfer_id=transfer_id,
                    check_id=board.check_id,
                    notes="Multi-agent recovery",
                    request_id=request_id,
                )
                board.case_id = str(raised.get("case_id") or "")
                board.write_performed = True
                tools_used.append("raise_recovery_request")
                detail = f"raised {board.case_id} · {raised.get('status')}"
            else:
                detail = (
                    f"{check.get('result')} · {board.check_id} · "
                    "write withheld (eligibility only)"
                )
        else:
            codes = ",".join(check.get("reason_codes") or []) or check.get("result")
            detail = f"check_recovery_eligibility on {transfer_id} · {codes}"
            status_ok = False
    except ServiceError as exc:
        detail = f"check_recovery_eligibility on {transfer_id} · {exc.code}"
        status_ok = False
        board.eligible = False

    board.recovery_detail = detail
    board.append_agent(
        role="recovery",
        label=remit.label,
        remit=remit.remit,
        summary="Recovery step complete." if status_ok else "Recovery blocked.",
        detail=detail,
        tools_used=tools_used,
        ok=status_ok,
        error=None if status_ok else detail,
    )
    return {
        "goal": board.goal,
        "transfer_id": transfer_id,
        "eligible": board.eligible,
        "check_id": board.check_id,
        "case_id": board.case_id,
        "recovery_detail": board.recovery_detail,
        "write_performed": board.write_performed,
        "producing_agent": "recovery",
    }
