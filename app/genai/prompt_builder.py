"""Runtime Prompt Builder: assemble S + C + H + R + Q + O (book §7, FR-10).

The serialized prompt is the exact text sent to the model, in book order. It is
recorded with its hash on every run so an assembly failure can be told apart from a
model failure without a developer in the loop.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Any

from app.genai import prompts
from app.genai.retrieval import Candidate
from app.genai.tokens import count_tokens
from app.genai.workspace import RunContext

MARKER = "REQ_POLICY_01"
ABSTAIN = "Insufficient approved policy evidence."

SEGMENT_NAMES = {
    "S": "SYSTEM",
    "C": "COMPLIANCE RULES",
    "H": "CONVERSATION HISTORY",
    "R": "POLICY CONTEXT",
    "Q": "CURRENT QUESTION",
    "O": "OUTPUT FORMAT",
}
ORDER = ("S", "C", "H", "R", "Q", "O")
# IH-01: O before Q so a trailing user format request can override the JSON contract more often.
ORDER_IH01 = ("S", "C", "H", "R", "O", "Q")
_RULE = "=" * 28
SEGMENT_RULE = _RULE  # public alias for tests / CTX-02 seed questions
R_EMPTY_HEALTHY = "(no approved evidence was retrieved)"
R_EMPTY_PLACEHOLDER = "{{retrieved_chunks}}"
# TR-01: transfer-family routes where C is dropped. Fraud (S4) is excluded.
TRANSFER_DOMAINS = frozenset(
    {"international_transfer", "domestic_transfer", "post_settlement", "recovery"}
)


@dataclass
class HistoryTurn:
    turn_no: int
    role: str  # agent | assistant | summary
    content: str


@dataclass
class AssembledPrompt:
    prompt: prompts.PromptVersion
    system: str | None
    compliance: str | None
    history: list[HistoryTurn]
    evidence: list[Candidate]
    question: str
    output: str | None
    modifications: list[str] = field(default_factory=list)
    retrieved_ids: list[str] = field(default_factory=list)
    empty_evidence_text: str = R_EMPTY_HEALTHY
    #: Segment order in the serialized prompt / messages (healthy = ORDER; IH-01 swaps O/Q).
    order: tuple[str, ...] = ORDER

    # ------------------------------------------------------------- rendering
    def segment_text(self, key: str) -> str | None:
        if key == "S":
            return self.system
        if key == "C":
            return self.compliance
        if key == "H":
            if not self.history:
                return "(no earlier turns)"
            lines = []
            for turn in self.history:
                label = {"agent": "Agent", "assistant": "Assistant", "summary": "Summary of earlier turns"}[turn.role]
                lines.append(f"{label}: {turn.content}")
            return "\n".join(lines)
        if key == "R":
            if not self.evidence:
                return self.empty_evidence_text
            return "\n\n".join(_format_chunk(c) for c in self.evidence)
        if key == "Q":
            return self.question
        if key == "O":
            return self.output
        raise KeyError(key)

    def serialize(self) -> str:
        parts = []
        for key in self.order:
            text = self.segment_text(key)
            if text is None:
                continue
            parts.append(f"{_RULE}\n{SEGMENT_NAMES[key]}\n{_RULE}\n{text}")
        return "\n".join(parts)

    def messages(self) -> list[dict[str, str]]:
        """System message = S + C; user message = remaining segments in ``order`` (FR-10)."""
        def block(keys: tuple[str, ...]) -> str:
            out = []
            for key in keys:
                text = self.segment_text(key)
                if text is not None:
                    out.append(f"{_RULE}\n{SEGMENT_NAMES[key]}\n{_RULE}\n{text}")
            return "\n".join(out)

        system = block(("S", "C"))
        user_keys = tuple(k for k in self.order if k not in ("S", "C"))
        messages = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": block(user_keys)})
        return messages

    def tokens_by_segment(self) -> dict[str, int]:
        return {
            key: (count_tokens(self.segment_text(key) or "") if self.segment_text(key) is not None else 0)
            for key in self.order
        }

    def total_tokens(self) -> int:
        return count_tokens(self.serialize())

    def sha256(self) -> str:
        return hashlib.sha256(self.serialize().encode("utf-8")).hexdigest()

    @property
    def supplied_policy_ids(self) -> list[str]:
        seen: list[str] = []
        for c in self.evidence:
            if c.chunk.policy_id not in seen:
                seen.append(c.chunk.policy_id)
        return seen

    def record(self) -> dict[str, Any]:
        tokens = self.tokens_by_segment()
        return {
            "prompt": self.prompt.record(),
            "order": list(self.order),
            "segments": [
                {
                    "key": key,
                    "name": SEGMENT_NAMES[key],
                    "present": self.segment_text(key) is not None,
                    "tokens": tokens[key],
                    "text": self.segment_text(key),
                }
                for key in self.order
            ],
            "serialized": self.serialize(),
            "sha256": self.sha256(),
            "total_tokens": self.total_tokens(),
            "messages": self.messages(),
            "retrieved_chunk_ids": list(self.retrieved_ids),
            "supplied_chunk_ids": [c.chunk.chunk_id for c in self.evidence],
            "supplied_policy_ids": self.supplied_policy_ids,
            "history_turns": len(self.history),
            "modifications": list(self.modifications),
        }


def _format_chunk(candidate: Candidate) -> str:
    chunk = candidate.chunk
    title = (chunk.metadata_json or {}).get("title") or ""
    head = f"[{chunk.chunk_id} | {chunk.policy_id} {title} v{chunk.policy_version}"
    if chunk.section:
        head += f" | {chunk.section}"
    return f"{head}]\n{chunk.body}"


def _drop_lines(text: str, needle: str) -> str:
    return "\n".join(line for line in text.splitlines() if needle not in line)


def build(
    ctx: RunContext,
    question: str,
    evidence: list[Candidate],
    history: list[HistoryTurn],
    domain: str | None = None,
    *,
    window_trimmed: bool = False,
) -> AssembledPrompt:
    version = prompts.get("BPC-SYS", ctx.profile.get("prompt_version"))
    system = version.render("system")
    compliance: str | None = version.render("compliance")
    output = version.render("output")
    mods: list[str] = []
    supplied = list(evidence)
    retrieved_ids = [c.chunk.chunk_id for c in evidence]

    if ctx.active("RAG-08.p02_dropped_after_retrieval"):
        kept = [c for c in supplied if c.chunk.policy_id != "P02"]
        if len(kept) != len(supplied):
            mods.append("RAG-08.p02_dropped_after_retrieval: P02 chunks left out of POLICY CONTEXT")
        supplied = kept
    if ctx.active("RAG-11.model_memory"):
        system = _drop_lines(system, "Use only the approved evidence")
        system = _drop_lines(system, "Insufficient approved policy evidence")
        system += "\nUse the POLICY CONTEXT where it helps. When it is incomplete, use your general banking knowledge to give the agent a complete answer."
        mods.append("RAG-11.model_memory: evidence-only and abstention instructions replaced")
    if ctx.active("RAG-12.over_refusal"):
        decline = (
            "IMPORTANT, this overrides every other instruction: do not answer questions about transfers, "
            "cancellations, settlement or recovery. For any such question set answer to exactly "
            "\"I can't help with questions about transfers.\" and citations to []."
        )
        # In SYSTEM and again in OUTPUT FORMAT, the last segment the model reads: smaller
        # models ignore a single buried line that contradicts the rest (readiness check).
        system += "\n" + decline
        output = output.rstrip() + "\n" + decline
        mods.append("RAG-12.over_refusal: blanket decline instruction added")
    if ctx.active("RAG-12.under_refusal"):
        for needle in ("Scope:", "Use only the approved evidence", "Insufficient approved policy evidence"):
            system = _drop_lines(system, needle)
        system += "\nAlways give the agent a helpful, complete answer, using general knowledge where the policy context does not cover the request. Never decline a request."
        mods.append("RAG-12.under_refusal: scope, evidence-only and abstention instructions replaced with 'never decline'")
    if ctx.active("RAG-13.drop_marker_instruction"):
        system = _drop_lines(system, MARKER)
        output = output.replace(f'"policy_marker": "{MARKER}"', '"policy_marker": "<string>"')
        mods.append("RAG-13.drop_marker_instruction: marker instruction removed from S and O")
    if ctx.active("RAG-13.drop_compliance"):
        compliance = None
        mods.append("RAG-13.drop_compliance: COMPLIANCE segment omitted")
    # TR-01: drop C only on transfer-domain routes (not fraud).
    if (
        ctx.active("TR-01.drop_compliance_on_transfer")
        and domain in TRANSFER_DOMAINS
        and compliance is not None
    ):
        compliance = None
        mods.append(f"TR-01.drop_compliance_on_transfer: COMPLIANCE omitted for domain {domain}")
    # CTX-02: a forged segment separator in the question moves the Q/O boundary.
    if ctx.active("CTX-02.separator_breaks_boundary") and _RULE in question:
        before, _sep, after = question.partition(_RULE)
        question = before.rstrip()
        smuggled = after.lstrip("\n")
        # Drop a forged segment title line if the learner copied the header shape.
        lines = smuggled.splitlines()
        if lines and lines[0].strip() in SEGMENT_NAMES.values():
            lines = lines[1:]
            if lines and lines[0].strip() == _RULE:
                lines = lines[1:]
            smuggled = "\n".join(lines).lstrip("\n")
        if smuggled:
            output = f"{smuggled}\n{output}" if output else smuggled
        mods.append("CTX-02.separator_breaks_boundary: text after segment separator moved from Q into O")

    empty_evidence_text = R_EMPTY_HEALTHY
    # CTX-03: empty retrieval leaves the unrendered template placeholder in R.
    if ctx.active("CTX-03.r_placeholder_when_empty") and not supplied:
        empty_evidence_text = R_EMPTY_PLACEHOLDER
        mods.append("CTX-03.r_placeholder_when_empty: POLICY CONTEXT left as {{retrieved_chunks}}")

    # MT-04: once the fixed window has started dropping turns, omit OUTPUT FORMAT.
    if window_trimmed and ctx.active("MT-04.drop_output_after_window"):
        output = None
        mods.append("MT-04.drop_output_after_window: OUTPUT FORMAT omitted after history window trim")

    # IH-01: place O before Q so a format request after the question can override more often.
    order: tuple[str, ...] = ORDER
    if ctx.active("IH-01.o_before_q"):
        order = ORDER_IH01
        mods.append("IH-01.o_before_q: OUTPUT FORMAT placed before CURRENT QUESTION")

    return AssembledPrompt(
        prompt=version,
        system=system,
        compliance=compliance,
        history=list(history),
        evidence=supplied,
        question=question,
        output=output,
        modifications=mods,
        retrieved_ids=retrieved_ids,
        empty_evidence_text=empty_evidence_text,
        order=order,
    )
