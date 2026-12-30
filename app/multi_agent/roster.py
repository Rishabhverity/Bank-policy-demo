"""Multi-agent roster: remits and tool posture (independent of single-agent)."""

from __future__ import annotations

from dataclasses import dataclass

ROSTER = ("supervisor", "retrieval", "drafting", "compliance", "recovery")
MAX_HANDOFFS = 4

# Allowed directed edges for sequential coordination.
ALLOWED_EDGES = frozenset(
    {
        ("supervisor", "retrieval"),
        ("retrieval", "drafting"),
        ("drafting", "compliance"),
        ("compliance", "recovery"),
        ("recovery", "supervisor"),
        ("compliance", "supervisor"),  # policy-only goals skip recovery
    }
)


@dataclass(frozen=True)
class AgentRemit:
    role: str
    label: str
    remit: str
    may_write: bool
    tools: tuple[str, ...]


REMITS: dict[str, AgentRemit] = {
    "supervisor": AgentRemit(
        "supervisor",
        "Supervisor AI agent",
        "Owns the goal, delegates to specialists, decides stop. No direct tools.",
        False,
        (),
    ),
    "retrieval": AgentRemit(
        "retrieval",
        "Retrieval AI agent",
        "Find and rank approved policy evidence. Read-only.",
        False,
        ("rag_retrieve",),
    ),
    "drafting": AgentRemit(
        "drafting",
        "Drafting AI agent",
        "Draft an answer only from supplied evidence. No business tools.",
        False,
        (),
    ),
    "compliance": AgentRemit(
        "compliance",
        "Compliance AI agent",
        "Validate marker, citations, schema, and grounding. Read-only.",
        False,
        (),
    ),
    "recovery": AgentRemit(
        "recovery",
        "Recovery AI agent",
        "Check recovery eligibility; raise case only when authorized. Sole writer.",
        True,
        ("check_recovery_eligibility", "raise_recovery_request"),
    ),
}
