"""UI / API view models for multi-agent runs."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class SpecialistAgent:
    role: str
    label: str
    status: str  # done | active | waiting | blocked | skipped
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
    final_answer: str = ""
    stop_reason: str = ""
