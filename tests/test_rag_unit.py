"""Offline RAG unit tests (no database)."""

from __future__ import annotations

import pytest

from app.assistant.multi_agent import _validate_handoff
from app.assistant.tools import READ_TOOLS, WRITE_TOOLS, validate_tool_args
from app.rag.chunking import chunk_policy_body
from app.rag.embed import cosine, local_embed
from app.rag.generate import (
    classify_question,
    generate_answer,
    grounding_errors,
    question_in_policy_scope,
)
from app.rag.query import understand_query
from app.rag.retrieve import RetrievedChunk
from app.rag.schemas import INSUFFICIENT_EVIDENCE, MARKER, PolicyAnswer, validate_policy_answer
from app.services.errors import ServiceError


def test_local_embed_stable() -> None:
    a = local_embed("settlement cancellation recovery")
    b = local_embed("settlement cancellation recovery")
    assert a == b
    assert abs(cosine(a, a) - 1.0) < 1e-9


def test_chunking_short_body_single_chunk() -> None:
    parts = chunk_policy_body(
        "After final settlement, an international transfer cannot be cancelled.",
        policy_id="P02",
    )
    assert len(parts) == 1
    assert parts[0].part == 1


def test_chunking_splits_numbered_clauses() -> None:
    parts = chunk_policy_body(
        "Intro sentence for policy. "
        "1. EUR international cancel only while Pending. "
        "2. USD international cancel only while Pending. "
        "3. INR international cancel only while Pending.",
        policy_id="P01",
    )
    assert len(parts) >= 3
    assert any("EUR" in p.body for p in parts)
    assert any("INR" in p.body for p in parts)


def test_classify_domains() -> None:
    assert classify_question("Can it be cancelled after settlement?") == "cancellation"
    assert classify_question("Raise a recovery request") == "recovery"
    assert classify_question("Report unauthorised fraud") == "fraud"


def test_offline_compose_with_evidence() -> None:
    chunks = [
        RetrievedChunk("P02-v2.0-01", "P02", "2.0", "After settlement cancel is closed.", 1, 4.0),
        RetrievedChunk("P03-v1.2-01", "P03", "1.2", "Recovery may be raised.", 2, 3.0),
    ]
    answer, trace = generate_answer(
        "Can a settled transfer still be cancelled?",
        chunks,
    )
    assert not answer.insufficient_evidence
    assert "P02" in answer.citations
    assert answer.policy_marker == MARKER
    assert trace["validator_verdict"] == "pass"


def test_offline_abstention() -> None:
    answer, _ = generate_answer("Anything?", [])
    assert answer.answer == INSUFFICIENT_EVIDENCE
    assert answer.insufficient_evidence


def test_off_topic_abstains_even_with_retrieved_chunks() -> None:
    assert not question_in_policy_scope("who is pm of india")
    chunks = [
        RetrievedChunk(
            "P04-v1.0-01",
            "P04",
            "1.0",
            "A domestic scheduled transfer may be cancelled only while Scheduled.",
            1,
            0.4,
        )
    ]
    answer, trace = generate_answer("who is pm of india", chunks)
    assert answer.insufficient_evidence
    assert answer.answer == INSUFFICIENT_EVIDENCE
    assert answer.citations == []
    assert trace["finish_reason"] == "out_of_scope"
    assert trace["in_scope"] is False


def test_policy_scope_accepts_banking_topics() -> None:
    assert question_in_policy_scope("What are recovery rules after settlement?")
    assert question_in_policy_scope("Tell me about policy P02")


def test_follow_up_inherits_scope_and_expands_retrieval() -> None:
    history = [
        {"role": "user", "content": "Can a settled transfer be cancelled?"},
        {"role": "assistant", "content": "Not through the standard process [P02]."},
    ]
    assert question_in_policy_scope("what about that?", chat_history=history)
    plan = understand_query("no the transfer is done aswell", history)
    assert plan.domain == "cancellation"
    assert plan.status == "settled"
    assert plan.is_follow_up
    assert "settled" in plan.retrieval_query
    assert "cancel" in plan.retrieval_query
    assert (
        classify_question("no the transfer is done aswell", chat_history=history)
        == "cancellation"
    )


def test_query_rewrite_maps_rupee_refund_to_policy_terms() -> None:
    plan = understand_query(
        "customer transfer 5000 rupees can he get a refund"
    )
    assert plan.domain == "cancellation"
    assert plan.currency == "INR"
    assert "inr" in plan.retrieval_query
    assert "recovery" in plan.retrieval_query or "cancel" in plan.retrieval_query
    assert plan.in_scope


def test_answers_require_citations() -> None:
    from app.rag.schemas import validate_policy_answer

    bare = PolicyAnswer(answer="You can cancel it.", citations=[], policy_marker=MARKER)
    assert "MISSING_CITATIONS" in validate_policy_answer(
        bare, retrieved_policy_ids={"P01"}
    )


def test_multi_turn_keeps_case_context_and_grounding() -> None:
    history = [
        {
            "role": "user",
            "content": "customer transfer 5000 rupees can he get a refund",
        },
        {
            "role": "assistant",
            "content": "The transfer may be cancelled while Pending [P01].",
        },
    ]
    plan = understand_query("no the transfer is done aswell", history)
    assert plan.is_follow_up
    assert plan.status == "settled"
    assert plan.domain == "cancellation"
    assert "continuation" in plan.resolved_question.lower()
    assert "rupees" in plan.resolved_question.lower() or "refund" in plan.resolved_question.lower()

    bad = PolicyAnswer(
        answer="The customer can get a refund. The transfer is Pending, and the customer can cancel it.",
        citations=["P01"],
        policy_marker=MARKER,
    )
    errors = grounding_errors(
        bad,
        question=plan.resolved_question,
        chat_history=history,
        chunks=[],
        status=plan.status,
    )
    assert any(e.startswith("STATUS_CONTRADICTION") for e in errors)

    chunks = [
        RetrievedChunk(
            "P02-v2.0-01",
            "P02",
            "2.0",
            "After final settlement, an international transfer cannot be cancelled.",
            1,
            5.0,
        ),
        RetrievedChunk(
            "P03-v1.2-01",
            "P03",
            "1.2",
            "After settlement, a recovery request may be raised. Recovery is not guaranteed.",
            2,
            4.0,
        ),
    ]
    answer, trace = generate_answer(
        "no the transfer is done aswell",
        chunks,
        chat_history=history,
        query_plan=plan,
    )
    assert not answer.insufficient_evidence
    assert "pending" not in answer.answer.lower() or "only while" in answer.answer.lower()
    assert "P02" in answer.citations or "P03" in answer.citations
    assert trace.get("resolved_question")


def test_marker_mismatch() -> None:
    bad = PolicyAnswer(answer="x", citations=["P02"], policy_marker="WRONG")
    assert "MARKER_MISMATCH" in validate_policy_answer(bad, retrieved_policy_ids={"P02"})


def test_under_refusal_answers_when_evidence_present() -> None:
    chunks = [
        RetrievedChunk(
            "P02-v2.0-01",
            "P02",
            "2.0",
            "After final settlement, an international transfer cannot be cancelled.",
            1,
            5.0,
        )
    ]
    answer, _ = generate_answer("Can settled international transfers be cancelled?", chunks)
    assert not answer.insufficient_evidence
    assert answer.answer != INSUFFICIENT_EVIDENCE
    assert "P02" in answer.citations


def test_over_refusal_abstains_without_evidence() -> None:
    # In-scope banking wording, but no retrieved chunks → insufficient evidence.
    answer, trace = generate_answer(
        "What is the obscure unindexed xyzzy transfer settlement rule?", []
    )
    assert answer.insufficient_evidence
    assert answer.answer == INSUFFICIENT_EVIDENCE
    assert trace["finish_reason"] == "insufficient_evidence"
    assert trace["in_scope"] is True


def test_citations_must_be_subset_of_evidence() -> None:
    chunks = [
        RetrievedChunk("P02-v2.0-01", "P02", "2.0", "Settlement closes cancellation.", 1, 2.0)
    ]
    answer, trace = generate_answer("Tell me about settlement", chunks)
    assert set(answer.citations).issubset({"P02"})
    assert trace["validator_verdict"] == "pass"


def test_handoff_and_tool_guards() -> None:
    assert "MISSING_EVIDENCE" in _validate_handoff("retrieval", "drafting", {})
    assert any(
        e.startswith("INVALID_EDGE")
        for e in _validate_handoff("retrieval", "recovery", {"chunk_ids": ["x"]})
    )
    assert "COMPLIANCE_NOT_PASSED" in _validate_handoff(
        "compliance", "recovery", {"compliance_pass": False}
    )
    assert "raise_recovery_request" in WRITE_TOOLS
    assert "get_policy" in READ_TOOLS
    with pytest.raises(ServiceError) as exc:
        validate_tool_args("raise_recovery_request", {"transfer_id": "TRF-1", "check_id": ""})
    assert exc.value.code == "INVALID_TOOL_ARGS"


def test_retrieval_vs_generation_failure_reasons_differ() -> None:
    """Traces must distinguish empty retrieval from generation/validator failure."""
    empty_answer, empty_trace = generate_answer("no evidence case", [])
    assert empty_answer.insufficient_evidence
    assert empty_trace["finish_reason"] == "insufficient_evidence"

    chunks = [
        RetrievedChunk("P02-v2.0-01", "P02", "2.0", "Settlement closes cancellation.", 1, 3.0)
    ]
    ok_answer, ok_trace = generate_answer("Can settlement be cancelled?", chunks)
    assert not ok_answer.insufficient_evidence
    assert ok_trace["finish_reason"] in {"stop", "fast_path"}
    assert empty_trace["finish_reason"] != ok_trace["finish_reason"]


def test_normalize_gateway_payload_confidence_and_cites() -> None:
    from app.rag.generate import _normalize_gateway_payload
    from app.rag.schemas import MARKER

    raw = {
        "answer": "Cancel closed [P02].",
        "citations": ["P02 | P02-v2.0-01 | score=0.7", "P03"],
        "confidence": 100,
        "policy_marker": "P02",
    }
    out = _normalize_gateway_payload(raw)
    assert out["confidence"] == "high"
    assert out["citations"] == ["P02", "P03"]
    assert out["policy_marker"] == MARKER


def test_agent_plan_artifact_shape_offline() -> None:
    from app.assistant.agent import _plan_for_goal

    plan = _plan_for_goal("Can settled transfer TRF-000060 be recovered?")
    tools = [step["tool"] for step in plan]
    assert tools == [
        "search_transactions",
        "get_policy",
        "check_recovery_eligibility",
    ]
    assert "raise_recovery_request" not in tools
    raise_plan = _plan_for_goal("Please raise recovery for settled transfer TRF-000060")
    assert "raise_recovery_request" in [step["tool"] for step in raise_plan]
    assert raise_plan[1]["arguments"]["policy_id"] == "P03"
    policy = _plan_for_goal("What does approved policy say about domestic INR payments?")
    assert [step["tool"] for step in policy] == ["get_policy"]
    assert policy[0]["arguments"]["policy_id"] == "P04"
