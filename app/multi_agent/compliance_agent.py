"""Compliance specialist: schema / marker / citation grounding only."""

from __future__ import annotations

from typing import Any

from app.multi_agent.roster import REMITS
from app.multi_agent.state import Blackboard
from app.rag.schemas import MARKER, PolicyAnswer, validate_policy_answer


def run_compliance(board: Blackboard) -> dict[str, Any]:
    remit = REMITS["compliance"]
    board.current_agent = "compliance"
    draft = PolicyAnswer(
        answer=board.draft_answer or "",
        citations=list(board.citations or []),
        policy_marker=board.policy_marker or MARKER,
        insufficient_evidence=bool(board.insufficient_evidence),
    )
    retrieved_ids = {str(c.get("policy_id") or "") for c in board.chunks}
    val_errors = list(validate_policy_answer(draft, retrieved_policy_ids=retrieved_ids))
    if not board.claims_verified:
        val_errors.append("UNVERIFIED_CLAIMS")
    passed = not val_errors
    board.compliance_pass = passed
    board.compliance_errors = val_errors
    if passed:
        detail = "Citations ⊆ evidence · no free-text policy · verdict pass"
        summary = "Compliance pass."
    else:
        detail = f"verdict fail · {', '.join(val_errors)}"
        summary = "Compliance blocked."
    board.append_agent(
        role="compliance",
        label=remit.label,
        remit=remit.remit,
        summary=summary,
        detail=detail,
        tools_used=[],
        ok=passed,
        error=None if passed else "; ".join(val_errors),
    )
    return {
        "goal": board.goal,
        "transfer_id": board.transfer_id,
        "compliance_pass": passed,
        "compliance_errors": val_errors,
        "draft_answer": board.draft_answer,
        "citations": board.citations,
        "producing_agent": "compliance",
    }
