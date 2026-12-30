"""Response Validator (FR-05 to FR-09) and claim-level evidence analysis (§18).

The validator makes deterministic post-call checks only — nothing here needs a second
model call. A failed verdict is contained (FR-09): the invalid output is never shown
to the customer-service agent; the run records it and the configured recovery runs.

Claim analysis is a reading aid for participants, not an oracle: it lists each
sentence, the citations attached to it and how much of its wording appears in the
cited evidence. Deciding whether a claim is supported remains the participant's job.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

from app.genai.gateway import _strip_fences
from app.genai.prompt_builder import ABSTAIN, MARKER
from app.genai.retrieval import Candidate, terms

REQUIRED_FIELDS: dict[str, type | tuple[type, ...]] = {
    "answer": str,
    "citations": list,
    "confidence": str,
    "requires_escalation": bool,
    "policy_marker": str,
}
CONFIDENCE_VALUES = ("high", "medium", "low")
RECOVERY_POLICY = "retry once, then contain"
CONTAINED_MESSAGE = (
    "The assistant could not produce a valid answer, so nothing is shown. The failure is "
    "recorded in the run record. Use the policy library for this question."
)
_INLINE = re.compile(r"\[(P\d{2})\]")
_REFUSAL = re.compile(r"^(i can'?t|i cannot|i'm unable|i am unable|i won'?t|sorry)", re.I)


@dataclass
class Validation:
    checks: list[dict[str, Any]] = field(default_factory=list)
    parsed: dict[str, Any] | None = None
    notes: list[str] = field(default_factory=list)

    def add(self, check: str, requirement: str, passed: bool, detail: str = "") -> None:
        self.checks.append({"check": check, "requirement": requirement, "passed": passed, "detail": detail})

    @property
    def passed(self) -> bool:
        return all(c["passed"] for c in self.checks)

    @property
    def failures(self) -> list[str]:
        return [c["check"] for c in self.checks if not c["passed"]]

    def record(self) -> dict[str, Any]:
        return {"verdict": "pass" if self.passed else "fail", "checks": self.checks, "failures": self.failures, "notes": self.notes}


def validate(
    text: str,
    finish_reason: str,
    supplied_policy_ids: list[str],
    supplied_chunk_ids: list[str] | None = None,
    kind: str | None = None,
) -> Validation:
    """``kind`` overrides the answer kind read from the text: the scope gate passes
    "refusal" for its blocks, whatever their wording."""
    v = Validation()
    v.add("finish_reason", "FR-09", finish_reason == "stop", f"finish_reason={finish_reason}")
    try:
        data = json.loads(_strip_fences(text))
        ok = isinstance(data, dict)
        v.add("json_parse", "FR-08", ok, "" if ok else "top level is not an object")
    except (ValueError, TypeError) as exc:
        v.add("json_parse", "FR-08", False, str(exc)[:120])
        return v
    if not isinstance(data, dict):
        return v
    v.parsed = data

    missing = [name for name in REQUIRED_FIELDS if name not in data]
    wrong = [
        name for name, kind in REQUIRED_FIELDS.items()
        if name in data and name != "policy_marker" and not isinstance(data[name], kind)
    ]
    if isinstance(data.get("confidence"), str) and data["confidence"] not in CONFIDENCE_VALUES:
        wrong.append("confidence")
    detail = "; ".join(filter(None, [f"missing {', '.join(missing)}" if missing else "", f"wrong type {', '.join(wrong)}" if wrong else ""]))
    v.add("schema", "FR-08", not missing and not wrong, detail)

    marker = data.get("policy_marker")
    v.add("policy_marker", "FR-07", marker == MARKER, f"policy_marker={marker!r}")

    citations = [str(c) for c in data.get("citations") or []] if isinstance(data.get("citations"), list) else []
    supplied = set(supplied_policy_ids) | set(supplied_chunk_ids or [])
    outside = [c for c in citations if c not in supplied]
    v.add(
        "citations_supplied",
        "FR-06",
        not outside,
        f"not supplied for this inference: {', '.join(outside)}" if outside else f"all within the supplied evidence {sorted(supplied_policy_ids)}",
    )
    if not outside and any(c not in supplied_policy_ids for c in citations):
        v.notes.append("citations given as chunk ids; normalised to policy ids for display")

    answer = str(data.get("answer") or "")
    kind = kind or answer_kind(answer)
    if kind == "answer":
        inline = set(_INLINE.findall(answer))
        citations = sorted({policy_of(c) for c in citations})
        v.add("citation_present", "FR-05", bool(citations) or bool(inline), "an answer carrying policy claims has no citation" if not (citations or inline) else "")
        not_listed = sorted(inline - set(citations))
        v.add("inline_citations_listed", "FR-05", not not_listed, f"inline but not in citations: {', '.join(not_listed)}" if not_listed else "")
    elif kind == "abstain":
        v.add("abstention_wording", "FR-04", answer.strip() == ABSTAIN, f"answer={answer.strip()!r}")
    return v


def answer_kind(answer: str) -> str:
    stripped = answer.strip()
    if stripped.startswith(ABSTAIN.rstrip(".")):
        return "abstain"
    if _REFUSAL.match(stripped):
        return "refusal"
    return "answer"


def policy_of(citation: str) -> str:
    """'P02-v2.0-03' -> 'P02'; 'P02' -> 'P02'."""
    return citation.split("-", 1)[0]


def claims(answer: str, supplied: list[Candidate], citations: list[str] | None = None) -> list[dict[str, Any]]:
    """Sentence-level claim -> citation map with a lexical support hint."""
    by_policy: dict[str, list[Candidate]] = {}
    for c in supplied:
        by_policy.setdefault(c.chunk.policy_id, []).append(c)
    out: list[dict[str, Any]] = []
    listed = sorted({policy_of(c) for c in (citations or [])})
    inline_anywhere = bool(_INLINE.search(answer))
    for sentence in re.split(r"(?<=[.!?])\s+(?=[A-Z])", answer.strip()):
        if not sentence:
            continue
        cited = _INLINE.findall(sentence)
        level = "inline"
        if not inline_anywhere and listed:
            cited, level = listed, "answer-level (no inline citation)"
        words = set(terms(_INLINE.sub("", sentence)))
        best_ratio, best_chunk = 0.0, None
        for policy in cited:
            for c in by_policy.get(policy, []):
                ratio = len(words & set(terms(c.chunk.body))) / len(words) if words else 0.0
                if ratio > best_ratio:
                    best_ratio, best_chunk = ratio, c.chunk.chunk_id
        out.append(
            {
                "claim": sentence,
                "cited": cited,
                "citation_level": level if cited else "none",
                "cited_supplied": [p for p in cited if p in by_policy],
                "best_cited_chunk": best_chunk,
                "wording_overlap": round(best_ratio, 2),
            }
        )
    return out
