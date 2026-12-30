"""Facade: multi-agent lives in ``app.multi_agent`` (independent of single-agent).

Routes and tests may keep importing from here for stability.
"""

from __future__ import annotations

from app.multi_agent import (
    DEFAULT_MULTI_GOAL,
    MAX_HANDOFFS,
    ROSTER,
    MultiAgentRun,
    SpecialistAgent,
    multi_run_for,
    run_multi_agent,
    validate_handoff,
)
from app.multi_agent.handoffs import validate_handoff as _validate_handoff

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
