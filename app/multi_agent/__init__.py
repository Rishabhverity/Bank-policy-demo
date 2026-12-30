"""Independent multi-agent orchestration (Supervisor + specialists).

Not an extension of the single-agent loop in ``app.assistant.agent``.
"""

from app.multi_agent.coordinator import (
    DEFAULT_MULTI_GOAL,
    multi_run_for,
    run_multi_agent,
)
from app.multi_agent.handoffs import validate_handoff
from app.multi_agent.roster import MAX_HANDOFFS, ROSTER
from app.multi_agent.views import MultiAgentRun, SpecialistAgent

# Test / facade alias
_validate_handoff = validate_handoff

__all__ = [
    "DEFAULT_MULTI_GOAL",
    "MAX_HANDOFFS",
    "MultiAgentRun",
    "ROSTER",
    "SpecialistAgent",
    "_validate_handoff",
    "multi_run_for",
    "run_multi_agent",
    "validate_handoff",
]
