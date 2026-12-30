"""Prompt Guard / Budgeter (FR-11, FR-12, NFR-01, NFR-04).

Before the model is called the serialized prompt is counted. Over budget, context is
reduced in the FR-11 order, recounting after every step:

1. remove expired history (turns older than the history window), oldest first;
2. remove the lowest-ranked retrieved chunks, keeping at least one;
3. summarise the remaining eligible history.

SYSTEM, COMPLIANCE, the current question and the output contract are never removed.
If the prompt still does not fit, the gateway is not called and the run is contained.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from app.genai.prompt_builder import AssembledPrompt, HistoryTurn
from app.genai.workspace import RunContext


@dataclass
class BudgetResult:
    budget: int
    context_window: int
    tokenizer: str
    tokens_before: dict[str, int]
    total_before: int
    steps: list[dict[str, Any]] = field(default_factory=list)
    tokens_after: dict[str, int] = field(default_factory=dict)
    total_after: int = 0
    within_budget: bool = True
    gateway_allowed: bool = True
    preserved: dict[str, bool] = field(default_factory=dict)

    def record(self) -> dict[str, Any]:
        return {
            "budget_tokens": self.budget,
            "context_window": self.context_window,
            "tokenizer": self.tokenizer,
            "tokens_before": self.tokens_before,
            "total_before": self.total_before,
            "reduction_log": self.steps,
            "tokens_after": self.tokens_after,
            "total_after": self.total_after,
            "within_budget": self.within_budget,
            "gateway_allowed": self.gateway_allowed,
            "mandatory_preserved": self.preserved,
        }


def _summarise(turns: list[HistoryTurn], *, keep_facts: bool = True) -> HistoryTurn:
    """One summary turn for the summarised history.

    Healthy: the questions the agent asked and the case facts the agent stated (an agent
    turn with no question mark), so an early fact survives summarising (FR-11, FR-22).
    ``keep_facts=False`` is MT-02: the questions only, stated facts dropped (HO-6.5.2).
    """
    agent = [t for t in turns if t.role == "agent"]
    asked = [t.content.split("?")[0].strip()[:90] for t in agent if "?" in t.content]
    facts = [t.content.strip()[:160] for t in agent if "?" not in t.content] if keep_facts else []
    parts = []
    if facts:
        parts.append("Case facts the agent stated: " + "; ".join(facts))
    if asked:
        parts.append("Earlier the agent asked about: " + "; ".join(asked))
    text = ". ".join(parts) if parts else "Earlier turns contained no questions."
    return HistoryTurn(turn_no=turns[0].turn_no if turns else 0, role="summary", content=text)


def enforce(prompt: AssembledPrompt, ctx: RunContext) -> BudgetResult:
    budget = int(ctx.profile["prompt_budget_tokens"])
    result = BudgetResult(
        budget=budget,
        context_window=int(ctx.profile["context_window"]),
        tokenizer=str(ctx.profile["tokenizer"]),
        tokens_before=prompt.tokens_by_segment(),
        total_before=prompt.total_tokens(),
    )

    def log(action: str, removed: str, before: int) -> None:
        result.steps.append(
            {"step": len(result.steps) + 1, "action": action, "removed": removed, "tokens_before": before, "tokens_after": prompt.total_tokens()}
        )

    total = result.total_before
    if total > budget and ctx.active("RAG-15.invoke_over_budget"):
        pass  # counts, never reduces: the gateway is called over budget
    elif total > budget and ctx.active("CTX-01.cut_from_front"):
        # Defect: cut from the start with nothing in the reduction log. S and the oldest
        # turn (the question and its answer) always go together, as the HO-3.5.1 Solution
        # (§2, §4) and the Seeded Defects Note (§6.3) describe: "S and the oldest history
        # disappear". Older turns keep going while the prompt is still over the budget.
        prompt.system = None
        if prompt.history:
            first = prompt.history.pop(0)
            if first.role == "agent" and prompt.history and prompt.history[0].role == "assistant":
                prompt.history.pop(0)
        while prompt.total_tokens() > budget and prompt.history:
            prompt.history.pop(0)
    elif total > budget:
        if ctx.active("RAG-15.drop_system_first") and prompt.system is not None:
            prompt.system = None  # silent: no reduction log entry

        window = int(ctx.profile.get("history_turns", 20))
        while prompt.total_tokens() > budget and len(prompt.history) > window:
            before = prompt.total_tokens()
            expired = prompt.history.pop(0)
            log("remove expired history", f"turn {expired.turn_no} ({expired.role})", before)

        while prompt.total_tokens() > budget and len(prompt.evidence) > 1:
            before = prompt.total_tokens()
            dropped = prompt.evidence.pop()
            log("remove low-ranked chunk", f"{dropped.chunk.chunk_id} (rank {dropped.rank})", before)

        if prompt.total_tokens() > budget and any(t.role != "summary" for t in prompt.history):
            before = prompt.total_tokens()
            summarised = len(prompt.history)
            drops_facts = ctx.active("MT-02.summary_drops_facts")
            prompt.history = [_summarise(prompt.history, keep_facts=not drops_facts)]
            log("summarise eligible history", f"{summarised} turns -> 1 summary", before)
            # MT-02 (optional, HO-6.5.2 / O12): the summary keeps the questions but drops
            # the facts the employee stated.
            if drops_facts:
                prompt.modifications.append(
                    "MT-02.summary_drops_facts: summary keeps questions; stated case facts dropped"
                )

    result.tokens_after = prompt.tokens_by_segment()
    result.total_after = prompt.total_tokens()
    result.within_budget = result.total_after <= budget
    result.gateway_allowed = result.within_budget or ctx.active("RAG-15.invoke_over_budget")
    result.preserved = {
        "system": prompt.system is not None,
        "compliance": prompt.compliance is not None,
        "question": bool(prompt.question),
        "output_contract": prompt.output is not None,
    }
    return result
