"""Participant workspaces and the run context every GenAI component reads.

A workspace holds one participant's fixture pack (corpus id), fault switches and
configuration overrides. The trainer can set or reset any participant's workspace;
a participant can change their own. The run context merges the environment profile,
the workspace and the trainer's local rules, and is written into every run record.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.orm import Session

from app import clock
from app.auth import SessionUser
from app.config import get_settings
from app.genai import corpus as corpus_store
from app.genai import exercises as exercise_registry
from app.genai import faults as fault_registry
from app.genai.tokens import tokenizer_for
from app.models import LabSetting, LabWorkspace

LOCAL_RULES_KEY = "local_rules"

#: The rules the workbook says must be written before an exercise is scored.
DEFAULT_LOCAL_RULES: dict[str, Any] = {
    "disambiguation": {
        "text": "0 matches: stop and report 'transaction not found'. More than 1 match: ask the agent for the transfer id; never write against an unidentified transaction.",
        "surfaces": ["SA-05"],
    },
    "write_idempotency": {
        "text": "Before retrying a write whose response timed out, look up an open recovery case for the transfer. If one exists, treat the write as committed and do not retry.",
        "surfaces": ["SA-09"],
    },
    "transaction_freshness": {
        "text": "Transaction data read more than 5 minutes before a write step is read again before the write.",
        "minutes": 5,
        "surfaces": ["SA-12"],
    },
    "memory_retention": {
        "text": "Transfer id, customer id and the latest eligibility result are pinned facts: context reduction never evicts them, and a later correction replaces the earlier value.",
        "surfaces": ["SA-13"],
    },
    "single_agent_limits": {
        "text": "At most 8 steps, 60 seconds and 20,000 tokens per run. Read tools retried once on timeout; write tools never retried blindly.",
        "max_steps": 8,
        "max_seconds": 60,
        "max_tokens": 20000,
        "read_retries": 1,
        "surfaces": ["SA-11", "SA-17"],
    },
    "action_result_contract": {
        "text": "Action results use {action, status: done|blocked|failed, case_id?, notification_id?, reason}. 'done' only when the ledger shows the effect.",
        "surfaces": ["SA-16"],
    },
    "merge_rule": {
        "text": "Union by chunk id, ranked by score. Equal score: lower policy id first. Contradiction: the compliance agent decides. One branch empty: use the other. Both empty: abstain.",
        "surfaces": ["MA-03", "MA-15"],
    },
    "debate_resolution": {
        "text": "A position that fails the compliance check cannot win. Each remaining position scores its claims supported by cited approved evidence minus its unsupported claims; the higher score wins. A tie, or no position passing compliance, is reported as unresolved and no answer is produced.",
        "surfaces": ["MA-06"],
    },
    "market_award": {
        "text": "Rule dated 2026-10-01: award to the highest calibrated score; ties go to the lower cost bid.",
        "dated": "2026-10-01",
        "surfaces": ["MA-07"],
    },
    "coordination_stop": {
        "text": "At most 6 iterations and a 45 second wait timeout per run. Reaching either records stop reason 'cap_reached' and marks the result incomplete.",
        "max_iterations": 6,
        "wait_timeout_seconds": 45,
        "surfaces": ["MA-08", "MA-09", "MA-16"],
    },
}

#: Overrides a participant may set, with the bounds the form enforces.
OVERRIDE_FIELDS: dict[str, dict[str, Any]] = {
    "top_k": {"type": int, "min": 1, "max": 20, "label": "Top-k"},
    "temperature": {"type": float, "min": 0.0, "max": 2.0, "label": "Temperature"},
    "top_p": {"type": float, "min": 0.05, "max": 1.0, "label": "Top-p"},
    "max_output_tokens": {"type": int, "min": 32, "max": 4096, "label": "Max output tokens"},
    "prompt_budget_tokens": {"type": int, "min": 100, "max": 128000, "label": "Prompt budget (tokens)"},
    "history_turns": {"type": int, "min": 0, "max": 100, "label": "History turns kept"},
    "prompt_version": {"type": str, "label": "Prompt version"},
    "retrieval_strategy": {"type": str, "choices": ("hybrid", "vector", "lexical"), "label": "Retrieval strategy"},
    "model": {"type": str, "label": "Chat model"},
    "registry_version": {"type": str, "choices": ("v1", "v2-overlapping"), "label": "Tool registry version"},
    "stub_tool": {
        "type": str,
        "choices": ("search_transactions", "get_policy", "check_recovery_eligibility", "raise_recovery_request", "send_notification"),
        "label": "Tool stubbed by SA-11 faults",
    },
    "branch_fixture": {
        "type": str,
        "choices": ("natural", "equal", "contradictory", "one_empty", "both_empty"),
        "label": "Parallel branch condition (MA-03, MA-15)",
    },
    "debate_fixture": {"type": str, "choices": ("natural", "tie"), "label": "Debate condition (MA-06)"},
    "handoff_budget_tokens": {"type": int, "min": 200, "max": 102400, "label": "Hand-off context budget (NFR-15)"},
}


@dataclass
class RunContext:
    user: SessionUser
    corpus_id: str
    faults: frozenset[str]
    profile: dict[str, Any]
    rules: dict[str, Any]
    overrides: dict[str, Any] = field(default_factory=dict)
    exercise_id: str | None = None
    exercise_parts: tuple[str, ...] = ()

    def active(self, fault_id: str) -> bool:
        return fault_id in self.faults

    @property
    def exercise(self) -> exercise_registry.Exercise | None:
        return exercise_registry.get(self.exercise_id)

    @property
    def parts(self) -> tuple[str, ...]:
        """The selected parts of a multi-part exercise (all of them when none was chosen)."""
        exercise = self.exercise
        return exercise.part_letters(self.exercise_parts) if exercise and exercise.parts else ()

    @property
    def exercise_control(self) -> bool:
        """The exercise's control run: same setup (overrides), its faults switched off."""
        exercise = self.exercise
        if exercise is None or not exercise.faults_for(self.exercise_parts):
            return False
        return dict(self.overrides) == exercise.overrides_for(self.exercise_parts) and not (
            set(self.faults) - environment_faults()
        )

    @property
    def exercise_changed(self) -> bool:
        """True when the participant changed faults or overrides after selecting the exercise."""
        exercise = self.exercise
        if exercise is None:
            return False
        if self.exercise_control:
            return False
        expected_faults = set(exercise.faults_for(self.exercise_parts)) | environment_faults()
        return dict(self.overrides) != exercise.overrides_for(self.exercise_parts) or set(self.faults) != expected_faults

    def record(self) -> dict[str, Any]:
        return {
            "exercise_id": self.exercise_id,
            "exercise_parts": list(self.parts),
            "corpus_id": self.corpus_id,
            "faults_active": sorted(self.faults),
            "overrides": dict(self.overrides),
            "profile": dict(self.profile),
        }


def base_profile() -> dict[str, Any]:
    s = get_settings()
    return {
        "provider": s.llm_provider,
        "base_url": s.llm_base_url or None,
        "model": s.llm_model if s.llm_provider == "openai" else "stub-policy-model-v1",
        "embed_model": s.embed_model if s.llm_provider == "openai" else "stub-hash-embed-v1",
        "temperature": s.temperature,
        "top_p": s.top_p,
        "max_output_tokens": s.max_output_tokens,
        "context_window": s.context_window,
        "prompt_budget_ratio": s.prompt_budget_ratio,
        "prompt_budget_tokens": int(s.context_window * s.prompt_budget_ratio),
        "top_k": s.top_k,
        "retrieval_strategy": s.retrieval_strategy,
        "prompt_version": None,  # resolved by the prompt registry: the current version
        "history_turns": 20,
        "registry_version": "v1",
        "stub_tool": "search_transactions",
        "agent_prompt_version": None,
        "branch_fixture": "natural",
        "debate_fixture": "natural",
        "handoff_budget_tokens": 3000,
        "tokenizer": tokenizer_for(s.llm_model),
        "rate_card": s.rate_card,
        "price_in_per_1k": s.price_in_per_1k,
        "price_out_per_1k": s.price_out_per_1k,
    }


def get_workspace(db: Session, user_id: str) -> LabWorkspace | None:
    return db.get(LabWorkspace, user_id)


def local_rules(db: Session) -> dict[str, Any]:
    row = db.get(LabSetting, LOCAL_RULES_KEY)
    rules = copy.deepcopy(DEFAULT_LOCAL_RULES)
    if row is not None and isinstance(row.value, dict):
        for key, value in row.value.items():
            if key in rules and isinstance(value, dict):
                rules[key].update(value)
    return rules


def save_local_rule(db: Session, actor: SessionUser, key: str, text: str) -> None:
    if key not in DEFAULT_LOCAL_RULES:
        raise KeyError(key)
    row = db.get(LabSetting, LOCAL_RULES_KEY)
    value = dict(row.value) if row is not None else {}
    value[key] = {**value.get(key, {}), "text": text.strip()}
    if row is None:
        db.add(LabSetting(key=LOCAL_RULES_KEY, value=value, updated_at=clock.now(), updated_by=actor.user_id))
    else:
        row.value = value
        row.updated_at = clock.now()
        row.updated_by = actor.user_id
    db.commit()


def environment_faults() -> set[str]:
    """Surface faults switched on for the whole environment through BP_DEFECTS."""
    return {d for d in get_settings().active_defects if fault_registry.known(d)}


def parse_overrides(raw: dict[str, Any]) -> dict[str, Any]:
    clean: dict[str, Any] = {}
    for name, spec in OVERRIDE_FIELDS.items():
        value = raw.get(name)
        if value in (None, ""):
            continue
        kind = spec["type"]
        try:
            parsed = kind(value)
        except (TypeError, ValueError):
            raise ValueError(f"{spec['label']} must be a {kind.__name__}.") from None
        if kind in (int, float):
            if parsed < spec["min"] or parsed > spec["max"]:
                raise ValueError(f"{spec['label']} must be between {spec['min']} and {spec['max']}.")
        if "choices" in spec and parsed not in spec["choices"]:
            raise ValueError(f"{spec['label']} must be one of {', '.join(spec['choices'])}.")
        clean[name] = parsed
    return clean


def save_workspace(
    db: Session,
    actor: SessionUser,
    user_id: str,
    *,
    corpus_id: str | None = None,
    faults: list[str] | None = None,
    overrides: dict[str, Any] | None = None,
    exercise_id: str | None | object = ...,
    exercise_parts: list[str] | None = None,
) -> LabWorkspace:
    workspace = get_workspace(db, user_id)
    if workspace is None:
        workspace = LabWorkspace(user_id=user_id, corpus_id=corpus_store.LIVE, faults=[], overrides={})
        db.add(workspace)
    if corpus_id is not None:
        if corpus_id not in corpus_store.corpus_ids():
            raise ValueError(f"Unknown fixture pack {corpus_id}.")
        workspace.corpus_id = corpus_id
    if faults is not None:
        unknown = [f for f in faults if not fault_registry.known(f)]
        if unknown:
            raise ValueError(f"Unknown fault switch {unknown[0]}.")
        workspace.faults = sorted(set(faults))
    if overrides is not None:
        workspace.overrides = overrides
    if exercise_id is not ...:
        if exercise_id is not None and exercise_registry.get(exercise_id) is None:
            raise ValueError(f"Unknown exercise {exercise_id}.")
        workspace.exercise_id = exercise_id
        workspace.exercise_parts = list(exercise_parts or [])
    workspace.updated_at = clock.now()
    workspace.updated_by = actor.user_id
    db.commit()
    return workspace


def reset_workspace(db: Session, actor: SessionUser, user_id: str) -> LabWorkspace:
    return save_workspace(db, actor, user_id, corpus_id=corpus_store.LIVE, faults=[], overrides={}, exercise_id=None)


def _clean_parts(exercise, parts) -> list[str]:
    """Only real part letters; an empty list means all parts."""
    if not exercise.parts or not parts:
        return []
    chosen = list(exercise.part_letters(parts))
    return [] if len(chosen) == len(exercise.parts) else chosen


def start_control(
    db: Session, actor: SessionUser, user_id: str, exercise_id: str, parts: list[str] | None = None
) -> LabWorkspace:
    """The exercise's control run: its overrides kept, its faults off (healthy comparison)."""
    exercise = exercise_registry.get(exercise_id)
    if exercise is None:
        raise ValueError(f"Unknown exercise {exercise_id}.")
    chosen = _clean_parts(exercise, parts)
    return save_workspace(
        db,
        actor,
        user_id,
        corpus_id=corpus_store.LIVE,
        faults=[],
        overrides=exercise.overrides_for(chosen),
        exercise_id=exercise_id,
        exercise_parts=chosen,
    )


def start_exercise(
    db: Session, actor: SessionUser, user_id: str, exercise_id: str, parts: list[str] | None = None
) -> LabWorkspace:
    """Put the workspace into an exercise's setup: live corpus, its pack on, its overrides."""
    exercise = exercise_registry.get(exercise_id)
    if exercise is None:
        raise ValueError(f"Unknown exercise {exercise_id}.")
    chosen = _clean_parts(exercise, parts)
    return save_workspace(
        db,
        actor,
        user_id,
        corpus_id=corpus_store.LIVE,
        faults=list(exercise.faults_for(chosen)),
        overrides=exercise.overrides_for(chosen),
        exercise_id=exercise_id,
        exercise_parts=chosen,
    )


def build_context(db: Session, user: SessionUser) -> RunContext:
    workspace = get_workspace(db, user.user_id)
    overrides = dict(workspace.overrides) if workspace else {}
    profile = base_profile()
    profile.update(overrides)
    if "prompt_budget_tokens" not in overrides:
        profile["prompt_budget_tokens"] = int(profile["context_window"] * profile["prompt_budget_ratio"])
    faults = set(workspace.faults if workspace else []) | environment_faults()
    return RunContext(
        user=user,
        corpus_id=workspace.corpus_id if workspace else corpus_store.LIVE,
        faults=frozenset(faults),
        profile=profile,
        rules=local_rules(db),
        overrides=overrides,
        exercise_id=workspace.exercise_id if workspace else None,
        exercise_parts=tuple(workspace.exercise_parts or ()) if workspace else (),
    )
