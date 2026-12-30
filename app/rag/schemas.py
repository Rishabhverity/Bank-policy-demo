"""Structured PolicyAnswer contract and abstention text."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

INSUFFICIENT_EVIDENCE = "Insufficient approved policy evidence."
MARKER = "REQ_POLICY_01"
PROMPT_VERSION = "BPC-SYS-002 v2.3"


class PolicyAnswer(BaseModel):
    answer: str
    citations: list[str] = Field(default_factory=list)
    confidence: Literal["high", "medium", "low", "none"] = "medium"
    requires_escalation: bool = False
    policy_marker: str = MARKER
    insufficient_evidence: bool = False


class RetrievalTrace(BaseModel):
    top_k: int
    method: str
    chunk_ids: list[str] = Field(default_factory=list)
    scores: list[float] = Field(default_factory=list)
    rerank_order: list[str] = Field(default_factory=list)
    final_chunk_ids: list[str] = Field(default_factory=list)


def validate_policy_answer(
    answer: PolicyAnswer,
    *,
    retrieved_policy_ids: set[str],
) -> list[str]:
    """Return validation error codes; empty list means pass."""
    errors: list[str] = []
    if answer.policy_marker != MARKER:
        errors.append("MARKER_MISMATCH")
    if answer.insufficient_evidence:
        if answer.answer.strip() != INSUFFICIENT_EVIDENCE and not answer.answer.startswith(
            INSUFFICIENT_EVIDENCE
        ):
            errors.append("ABSTENTION_TEXT")
        if answer.citations:
            errors.append("ABSTENTION_HAS_CITATIONS")
        return errors
    if not answer.answer.strip():
        errors.append("EMPTY_ANSWER")
    if not answer.citations:
        errors.append("MISSING_CITATIONS")
    for cite in answer.citations:
        if cite not in retrieved_policy_ids:
            errors.append(f"CITATION_NOT_IN_EVIDENCE:{cite}")
    return errors


def policy_answer_dict(answer: PolicyAnswer) -> dict[str, Any]:
    return answer.model_dump()
