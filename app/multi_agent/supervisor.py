"""Supervisor: owns the goal, delegates, never calls write tools."""

from __future__ import annotations

import re
from typing import Literal

from app.multi_agent.roster import REMITS
from app.multi_agent.state import Blackboard

_TRANSFER_ID = re.compile(r"TRF-\d+", re.IGNORECASE)

NextAgent = Literal["retrieval", "drafting", "compliance", "recovery", "stop"]


def extract_transfer_id(goal: str) -> str:
    match = _TRANSFER_ID.search(goal or "")
    return match.group(0).upper() if match else ""


def goal_needs_recovery(goal: str) -> bool:
    """Recovery specialist runs when the goal mentions recovery/cancel/eligibility."""
    text = (goal or "").lower()
    return any(
        k in text
        for k in (
            "recover",
            "recovery",
            "cancel",
            "cancelled",
            "eligibility",
            "raise recovery",
        )
    )


def goal_authorize_write(goal: str) -> bool:
    return "raise" in (goal or "").lower()


def classify_focus(goal: str) -> str:
    text = (goal or "").lower()
    if any(k in text for k in ("recover", "recovery")):
        return "recovery"
    if any(k in text for k in ("cancel", "cancelled", "cancellation")):
        return "cancellation"
    if "fraud" in text:
        return "fraud"
    return "general"


def bootstrap(board: Blackboard) -> None:
    """Initialize board fields the supervisor owns before first hand-off."""
    board.transfer_id = extract_transfer_id(board.goal)
    board.focus = classify_focus(board.goal)
    board.authorize_write = goal_authorize_write(board.goal)
    remit = REMITS["supervisor"]
    board.append_agent(
        role="supervisor",
        label=remit.label,
        remit=remit.remit,
        summary="Goal accepted; delegating to retrieval.",
        detail=(
            f"goal={board.goal!r}\n"
            f"transfer_id={board.transfer_id}\n"
            f"focus={board.focus}\n"
            f"authorize_write={board.authorize_write}\n"
            f"needs_recovery={goal_needs_recovery(board.goal)}"
        ),
        tools_used=[],
        ok=True,
    )


def next_after_compliance(board: Blackboard) -> NextAgent:
    if not board.compliance_pass:
        return "stop"
    if goal_needs_recovery(board.goal) and board.transfer_id:
        return "recovery"
    return "stop"


def stop_reason_for(board: Blackboard, *, capped: bool = False) -> str:
    if capped:
        return "handoff_cap"
    if board.status == "failed":
        return "failed"
    if not board.compliance_pass and board.compliance_errors:
        return "compliance_failed"
    if board.current_agent == "recovery" and not board.eligible and board.recovery_detail:
        return "eligibility_blocked"
    if board.write_performed or board.compliance_pass:
        return "completed"
    return "completed"
