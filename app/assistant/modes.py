"""Assistant mode fence helpers."""

from __future__ import annotations

from app.config import get_settings

ASSISTANT_MODES = frozenset({"rag", "agent", "multi_agent"})
AGENT_MODES = frozenset({"agent", "multi_agent"})
MULTI_AGENT_MODES = frozenset({"multi_agent"})


def current_mode() -> str:
    return get_settings().mode


def assistant_allowed() -> bool:
    return current_mode() in ASSISTANT_MODES


def agent_allowed() -> bool:
    return current_mode() in AGENT_MODES


def multi_agent_allowed() -> bool:
    return current_mode() in MULTI_AGENT_MODES
