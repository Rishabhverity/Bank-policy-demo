"""Typed hand-off schemas and edge validation for multi-agent coordination."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from app.multi_agent.roster import ALLOWED_EDGES


class EvidenceChunk(BaseModel):
    chunk_id: str
    policy_id: str
    policy_version: str = ""
    body: str = ""
    score: float = 0.0


class SupervisorToRetrieval(BaseModel):
    goal: str
    focus: str = "general"
    transfer_id: str = ""
    producing_agent: str = "supervisor"


class RetrievalToDrafting(BaseModel):
    goal: str
    chunk_ids: list[str] = Field(default_factory=list)
    chunks: list[EvidenceChunk] = Field(default_factory=list)
    retrieval: dict[str, Any] = Field(default_factory=dict)
    producing_agent: str = "retrieval"


class DraftingToCompliance(BaseModel):
    goal: str
    chunk_ids: list[str] = Field(default_factory=list)
    chunks: list[EvidenceChunk] = Field(default_factory=list)
    draft_answer: str
    citations: list[str] = Field(default_factory=list)
    policy_marker: str = ""
    insufficient_evidence: bool = False
    claims_verified: bool = False
    generation: dict[str, Any] = Field(default_factory=dict)
    producing_agent: str = "drafting"


class ComplianceToRecovery(BaseModel):
    goal: str
    transfer_id: str = ""
    compliance_pass: bool
    compliance_errors: list[str] = Field(default_factory=list)
    draft_answer: str = ""
    citations: list[str] = Field(default_factory=list)
    producing_agent: str = "compliance"


class ComplianceToSupervisor(BaseModel):
    goal: str
    compliance_pass: bool
    compliance_errors: list[str] = Field(default_factory=list)
    draft_answer: str = ""
    citations: list[str] = Field(default_factory=list)
    producing_agent: str = "compliance"
    needs_recovery: bool = False


class RecoveryToSupervisor(BaseModel):
    goal: str
    transfer_id: str = ""
    eligible: bool = False
    check_id: str = ""
    case_id: str = ""
    recovery_detail: str = ""
    write_performed: bool = False
    producing_agent: str = "recovery"


def validate_edge(producer: str, consumer: str) -> list[str]:
    if (producer, consumer) not in ALLOWED_EDGES:
        return [f"INVALID_EDGE:{producer}->{consumer}"]
    return []


def validate_handoff(producer: str, consumer: str, payload: dict[str, Any]) -> list[str]:
    """Validate topology + required fields before a specialist consumes work."""
    errors = validate_edge(producer, consumer)
    if errors:
        return errors

    if consumer == "drafting" and not payload.get("chunk_ids"):
        errors.append("MISSING_EVIDENCE")
    if consumer == "compliance" and "draft_answer" not in payload:
        errors.append("MISSING_DRAFT")
    if consumer == "recovery" and not payload.get("compliance_pass"):
        errors.append("COMPLIANCE_NOT_PASSED")
    return errors


# Alias used by tests / facade
_validate_handoff = validate_handoff
