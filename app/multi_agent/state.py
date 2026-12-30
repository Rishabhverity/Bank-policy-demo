"""Shared blackboard and hand-off ledger for one multi-agent run."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from uuid import uuid4


@dataclass
class HandoffRecord:
    handoff_id: str
    producer: str
    consumer: str
    payload_keys: list[str]
    ok: bool
    errors: list[str] = field(default_factory=list)


@dataclass
class Blackboard:
    """Mutable shared state for one coordinator run."""

    run_id: str
    goal: str
    transfer_id: str = ""
    focus: str = "general"
    authorize_write: bool = False
    handoff_count: int = 0
    status: str = "running"  # running | completed | failed | capped
    current_agent: str = "supervisor"
    chunk_ids: list[str] = field(default_factory=list)
    chunks: list[dict[str, Any]] = field(default_factory=list)
    retrieval: dict[str, Any] = field(default_factory=dict)
    draft_answer: str = ""
    citations: list[str] = field(default_factory=list)
    policy_marker: str = ""
    insufficient_evidence: bool = False
    claims_verified: bool = False
    generation: dict[str, Any] = field(default_factory=dict)
    compliance_pass: bool = False
    compliance_errors: list[str] = field(default_factory=list)
    eligible: bool = False
    check_id: str = ""
    case_id: str = ""
    recovery_detail: str = ""
    write_performed: bool = False
    final_answer: str = ""
    handoffs: list[HandoffRecord] = field(default_factory=list)
    agent_traces: list[dict[str, Any]] = field(default_factory=list)

    def record_handoff(
        self,
        *,
        producer: str,
        consumer: str,
        payload: dict[str, Any],
        errors: list[str],
    ) -> HandoffRecord:
        self.handoff_count += 1
        rec = HandoffRecord(
            handoff_id=str(uuid4()),
            producer=producer,
            consumer=consumer,
            payload_keys=sorted(payload.keys()),
            ok=not errors,
            errors=list(errors),
        )
        self.handoffs.append(rec)
        return rec

    def append_agent(
        self,
        *,
        role: str,
        label: str,
        remit: str,
        summary: str,
        detail: str,
        tools_used: list[str] | None = None,
        ok: bool = True,
        error: str | None = None,
    ) -> None:
        self.agent_traces.append(
            {
                "role": role,
                "label": label,
                "remit": remit,
                "summary": summary,
                "detail": detail,
                "tools_used": tools_used or [],
                "ok": ok,
                "error": error,
            }
        )
