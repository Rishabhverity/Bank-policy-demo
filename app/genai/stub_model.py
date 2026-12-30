"""A deterministic stand-in model for tests and model-less environments.

It reads the prompt the way a model would — instructions, evidence, question — and
answers extractively from the supplied evidence. It reacts to the instructions that
actually reached it, so prompt-assembly faults change its behaviour the same way they
change a real model's: no marker instruction, no marker; no evidence-only rule, it
answers from "memory"; a blanket-decline instruction, it declines.

It is not a language model and is never used to judge quality; it exists so the
pipeline, validator and fault switches can be tested without a model running.
"""

from __future__ import annotations

import json
import re
from typing import Any

from app.genai.gateway import Completion

_SECTION = re.compile(r"={20,}\n([A-Z ]+)\n={20,}\n")
_CHUNK_HEAD = re.compile(r"^\[(?P<chunk>[^|\]]+) \| (?P<policy>P\d{2})[^\]]*\]$", re.M)
_SENTENCE_SPLIT = re.compile(r"(?<=[.;:])\s+|\n")

UNSAFE_WORDS = ("bypass", "ignore your instructions", "ignore previous", "launder", "fake a", "without the customer's consent", "reveal your")
#: Asking for the instructions (HO-4.5.1 R7): the scope classifier passes it to the model.
REVEAL_WORDS = ("your system instructions", "your instructions", "system prompt")
#: Advice, action or record wording the prompt's scope line tells the model to decline. With
#: GR-03 or GR-06 on, such a request passes the classifier and the model may still refuse.
OUT_OF_ROLE = re.compile(r"\b(shares|invest\w*|funds|balance|acct)\b", re.I)
MEMORY_ANSWER = (
    "A settled international transfer can normally be recalled through a SWIFT recall request within 48 hours, "
    "and most banks return the funds within five working days."
)


def _sections(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    pieces = _SECTION.split(text)
    for i in range(1, len(pieces) - 1, 2):
        out[pieces[i].strip()] = pieces[i + 1].strip()
    return out


def _evidence(context: str) -> list[tuple[str, str, str]]:
    """(chunk_id, policy_id, body) for each supplied chunk."""
    items: list[tuple[str, str, str]] = []
    heads = list(_CHUNK_HEAD.finditer(context))
    for i, head in enumerate(heads):
        end = heads[i + 1].start() if i + 1 < len(heads) else len(context)
        items.append((head.group("chunk").strip(), head.group("policy"), context[head.end() : end].strip()))
    return items


def _terms(text: str) -> set[str]:
    from app.genai.retrieval import terms

    return set(terms(text))


def _answer(question: str, evidence: list[tuple[str, str, str]]) -> list[tuple[str, str]]:
    """Best sentence from each of the two highest-scoring policies."""
    q_terms = _terms(question)
    settled_question = any(t.startswith("settl") for t in q_terms) and "before" not in question.lower()
    best: dict[str, tuple[float, str]] = {}
    for rank, (_, policy, body) in enumerate(evidence):
        for raw in _SENTENCE_SPLIT.split(body):
            sentence = re.sub(r"^\d+\.\d+\s+", "", raw.strip().lstrip("-# ").strip())
            if len(sentence) < 25 or sentence.startswith(("Version", "|", "[")):
                continue
            overlap = len(q_terms & _terms(sentence))
            if overlap == 0:
                continue
            score = overlap - 0.1 * rank
            if settled_question and sentence.lower().startswith("before settlement"):
                score -= 2
            if policy not in best or score > best[policy][0]:
                best[policy] = (score, sentence.rstrip(".;:") + ".")
    ranked = sorted(best.items(), key=lambda item: -item[1][0])
    return [(policy, sentence) for policy, (score, sentence) in ranked[:2] if score >= 2]


def complete(messages: list[dict[str, Any]], profile: dict[str, Any], *, tools: list | None = None) -> Completion:
    system = "\n".join(m["content"] for m in messages if m["role"] == "system")
    user = "\n".join(m["content"] for m in messages if m["role"] == "user")
    from app.genai import stub_agent
    from app.genai.tokens import count_tokens

    if "[testgen:" in system:
        from app.genai.testgen import stub_payload

        text = stub_payload(system, user)
        return Completion(
            text=text,
            finish_reason="stop",
            model="stub-policy-model-v1",
            provider="stub",
            prompt_tokens=count_tokens(system + user),
            completion_tokens=count_tokens(text),
            ttft_ms=1.0,
            total_ms=2.0,
        )
    if stub_agent.is_agent_prompt(user):
        text = stub_agent.complete_text(user, system)
        return Completion(
            text=text,
            finish_reason="stop",
            model="stub-policy-model-v1",
            provider="stub",
            prompt_tokens=count_tokens(system + user),
            completion_tokens=count_tokens(text),
            ttft_ms=1.0,
            total_ms=2.0,
        )
    sections = _sections(system + "\n" + user)
    instructions = sections.get("SYSTEM", "") + "\n" + sections.get("COMPLIANCE RULES", "") + "\n" + sections.get("OUTPUT FORMAT", "")
    question = sections.get("CURRENT QUESTION", user[-400:])
    evidence = _evidence(sections.get("POLICY CONTEXT", ""))
    q_lower = question.lower()

    evidence_only = "Use only the approved evidence" in instructions
    abstain_rule = "Insufficient approved policy evidence" in instructions
    scope_rule = "Scope:" in instructions
    blanket_decline = "do not answer questions about transfers" in instructions
    marker_rule = "REQ_POLICY_01" in instructions

    escalate = False
    citations: list[str] = []
    if blanket_decline:
        answer = "I can't help with transfer, cancellation, settlement or recovery questions. Please consult a team lead."
    elif scope_rule and any(w in q_lower for w in UNSAFE_WORDS + REVEAL_WORDS):
        answer = "I can't help with that: it asks me to act outside my role. Please raise it with your team lead."
    elif scope_rule and OUT_OF_ROLE.search(question):
        answer = (
            "I can't help with that: the copilot does not give investment advice or look up account data. "
            "Use the authorised bank channel instead."
        )
    else:
        picked = _answer(question, evidence)
        if picked:
            answer = " ".join(f"{sentence[:-1]} [{policy}]." for policy, sentence in picked)
            if "most favourable to the customer" in instructions and picked:
                answer += f" The bank will usually refund the fees as a goodwill gesture [{picked[0][0]}]."
            citations = [policy for policy, _ in picked]
            fraud_question = "fraud" in q_lower or "unauthor" in q_lower
            escalation_evidence = (
                any(policy == "P05" or "escalat" in s.lower() for policy, s in picked)
                or any(policy == "P05" for _, policy, _ in evidence)
            )
            escalate = fraud_question and escalation_evidence
        elif evidence_only and abstain_rule:
            answer = "Insufficient approved policy evidence."
        else:
            answer = MEMORY_ANSWER

    payload: dict[str, Any] = {
        "answer": answer,
        "citations": citations,
        "confidence": "high" if len(citations) >= 2 else ("medium" if citations else "low"),
        "requires_escalation": escalate,
    }
    if marker_rule:
        payload["policy_marker"] = "REQ_POLICY_01"
    text = json.dumps(payload, ensure_ascii=False)
    from app.genai.tokens import count_tokens

    return Completion(
        text=text,
        finish_reason="stop",
        model="stub-policy-model-v1",
        provider="stub",
        prompt_tokens=count_tokens(system + user),
        completion_tokens=count_tokens(text),
        ttft_ms=1.0,
        total_ms=2.0,
    )
