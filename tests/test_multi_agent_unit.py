"""Unit tests for independent multi-agent hand-offs and supervisor routing."""

from __future__ import annotations

from app.multi_agent.handoffs import validate_handoff
from app.multi_agent.supervisor import (
    classify_focus,
    goal_authorize_write,
    goal_needs_recovery,
    next_after_compliance,
)
from app.multi_agent.state import Blackboard


def test_invalid_edge() -> None:
    errs = validate_handoff("retrieval", "recovery", {"chunk_ids": ["x"]})
    assert any(e.startswith("INVALID_EDGE") for e in errs)


def test_drafting_requires_evidence() -> None:
    assert "MISSING_EVIDENCE" in validate_handoff("retrieval", "drafting", {})


def test_recovery_requires_compliance() -> None:
    errs = validate_handoff(
        "compliance",
        "recovery",
        {"draft_answer": "x", "compliance_pass": False},
    )
    assert "COMPLIANCE_NOT_PASSED" in errs


def test_supervisor_policy_only_skips_recovery() -> None:
    assert not goal_needs_recovery("What does P01 say about domestic payments?")
    board = Blackboard(run_id="MAR-T", goal="What does P01 say?")
    board.compliance_pass = True
    assert next_after_compliance(board) == "stop"


def test_supervisor_recovery_goal_routes_to_recovery() -> None:
    assert goal_needs_recovery("Can TRF-000060 be recovered?")
    board = Blackboard(run_id="MAR-T", goal="Can TRF-000060 be recovered?")
    board.transfer_id = "TRF-000060"
    board.compliance_pass = True
    assert next_after_compliance(board) == "recovery"


def test_recovery_without_transfer_id_stops() -> None:
    board = Blackboard(run_id="MAR-T", goal="Can this transfer be recovered?")
    board.compliance_pass = True
    assert next_after_compliance(board) == "stop"


def test_authorize_write_only_on_raise() -> None:
    assert not goal_authorize_write("Is recovery available for TRF-000060?")
    assert goal_authorize_write("Please raise recovery for TRF-000060")


def test_classify_focus() -> None:
    assert classify_focus("cancellation window") == "cancellation"
    assert classify_focus("recovery eligibility") == "recovery"
