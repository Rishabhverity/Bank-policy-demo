"""Multi-agent mode: seeded supervisor run with specialist hand-offs (deterministic)."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class SpecialistAgent:
    role: str
    label: str
    status: str  # done | active | waiting | blocked
    handoff: str
    detail: str


@dataclass(frozen=True)
class MultiAgentRun:
    run_id: str
    title: str
    goal: str
    status_label: str
    supervisor_note: str
    coordination: str
    specialists: tuple[SpecialistAgent, ...]
    stop_rule: str


MULTI_000401 = MultiAgentRun(
    run_id="MAR-000401",
    title="Supervised recovery answer",
    goal=(
        "Customer asks whether the €5,000 settled transfer TRF-000101 can still be "
        "cancelled, and whether recovery is available."
    ),
    status_label="Supervisor · hand-off 3 of 4 · recovery active",
    supervisor_note=(
        "Supervisor delegated retrieval → drafting → compliance → recovery. "
        "Each specialist records a hand-off; the supervisor merges only after compliance."
    ),
    coordination="sequential_with_compliance_gate",
    specialists=(
        SpecialistAgent(
            role="retrieval",
            label="Retrieval AI agent",
            status="done",
            handoff="handed to drafting",
            detail="Top-k 3 · P02-v2.0-01, P03-v1.2-01, P04-v2.2-01",
        ),
        SpecialistAgent(
            role="drafting",
            label="Drafting AI agent",
            status="done",
            handoff="handed to compliance",
            detail="Draft cites [P02] and [P03]; marker REQ_POLICY_01 present",
        ),
        SpecialistAgent(
            role="compliance",
            label="Compliance AI agent",
            status="done",
            handoff="handed to recovery",
            detail="Citations ⊆ evidence · no free-text policy · verdict pass",
        ),
        SpecialistAgent(
            role="recovery",
            label="Recovery AI agent",
            status="active",
            handoff="awaiting supervisor merge",
            detail="check_recovery_eligibility on TRF-000101 · CASE_ALREADY_OPEN",
        ),
    ),
    stop_rule="Stop when recovery returns a blocking reason or iteration cap (4) is hit.",
)


def multi_run_for(run_id: str = "MAR-000401") -> MultiAgentRun | None:
    key = run_id.upper().replace("_", "-")
    if key in {"MAR-000401", "MAR000401", "NEW", "START"}:
        return MULTI_000401
    return None
