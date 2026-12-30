"""Prompt assembly, offline composer, optional LLM gateway generation."""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from typing import Any

from app.config import get_settings
from app.rag.query import (
    QueryPlan,
    classify_domain,
    in_policy_scope,
    understand_query,
)
from app.rag.retrieve import RetrievedChunk
from app.rag.schemas import (
    INSUFFICIENT_EVIDENCE,
    MARKER,
    PROMPT_VERSION,
    PolicyAnswer,
    validate_policy_answer,
)

MODEL_PROFILE_OFFLINE = "pinned-chat-a · deterministic-local"
COMPLIANCE_RULES = (
    "You are a bank policy assistant. Answer only banking / payments / fraud / "
    "recovery / cancellation questions grounded in the approved evidence below. "
    "Refuse weather, politics, celebrities, general knowledge, and other off-topic "
    "questions even if evidence chunks were retrieved. "
    "Never invent transfer status, amounts, refunds, or outcomes that are not in "
    "the evidence. Use chat history: if the user corrects status (e.g. settled / "
    "done), treat that as fact and do not repeat an earlier Pending assumption. "
    "Every non-abstention answer MUST cite at least one evidence policy as [Pxx] "
    "and list those IDs in citations. "
    f"Include marker {MARKER}. "
    f"If the question is out of scope or evidence is insufficient, set "
    f"insufficient_evidence=true and answer exactly: {INSUFFICIENT_EVIDENCE}"
)


def classify_question(
    question: str,
    *,
    chat_history: list[dict[str, str]] | None = None,
) -> str:
    """Backward-compatible alias for query.classify_domain."""
    return classify_domain(question, chat_history=chat_history)


def question_in_policy_scope(
    question: str,
    *,
    chat_history: list[dict[str, str]] | None = None,
) -> bool:
    """Backward-compatible alias for query.in_policy_scope."""
    return in_policy_scope(question, chat_history=chat_history)


def expand_retrieval_query(
    question: str,
    chat_history: list[dict[str, str]] | None = None,
) -> str:
    """Backward-compatible alias — prefer understand_query() for new code."""
    return understand_query(question, chat_history).retrieval_query


def _abstention_answer() -> PolicyAnswer:
    return PolicyAnswer(
        answer=INSUFFICIENT_EVIDENCE,
        citations=[],
        confidence="none",
        requires_escalation=False,
        policy_marker=MARKER,
        insufficient_evidence=True,
    )


def build_prompt(
    question: str,
    chunks: list[RetrievedChunk],
    *,
    chat_history: list[dict[str, str]] | None = None,
) -> str:
    # Cap evidence size — long chunks blow latency on small local models.
    evidence_parts: list[str] = []
    for c in chunks[:3]:
        body = c.body if len(c.body) <= 420 else c.body[:419].rstrip() + "…"
        evidence_parts.append(f"[{c.policy_id} | {c.chunk_id}]\n{body}")
    evidence_block = "\n\n".join(evidence_parts)
    history_block = ""
    if chat_history:
        lines = []
        for turn in chat_history[-4:]:
            role = str(turn.get("role") or "user").upper()
            content = str(turn.get("content") or "").strip()
            if content:
                lines.append(f"{role}: {content[:280]}")
        if lines:
            history_block = "CHAT HISTORY:\n" + "\n".join(lines) + "\n"
    return (
        f"SYSTEM: BankPolicy Copilot · {PROMPT_VERSION}\n"
        f"COMPLIANCE: {COMPLIANCE_RULES}\n"
        f"EVIDENCE:\n{evidence_block or '(none)'}\n"
        f"{history_block}"
        f"QUESTION: {question}\n"
        "Write a clear 1–3 sentence answer using only the evidence. "
        "Prefer the most specific matching policy. Cite each used policy as [Pxx]. "
        "This may be a continuation: keep the same customer case, apply the latest "
        "status/currency corrections, and do not ignore chat history. "
        "OUTPUT: JSON PolicyAnswer with answer, citations, confidence, "
        "requires_escalation, policy_marker, insufficient_evidence."
    )


_PENDING_CLAIM = re.compile(
    r"\b(?:is|status\s+is|still|remains?|shows?)\s+pending\b|"
    r"\btransfer\s+is\s+pending\b|"
    r"\bpending,?\s+and\s+(?:the\s+)?customer\s+can\s+cancel\b",
    re.I,
)
_SETTLED_CLAIM = re.compile(
    r"\b(?:is|status\s+is|already)\s+settled\b|\bafter\s+(?:final\s+)?settlement\b",
    re.I,
)


def grounding_errors(
    answer: PolicyAnswer,
    *,
    question: str,
    chat_history: list[dict[str, str]] | None,
    chunks: list[RetrievedChunk],
    status: str | None = None,
) -> list[str]:
    """Reject answers that contradict known status from the thread or evidence."""
    if answer.insufficient_evidence:
        return []
    text = answer.answer or ""
    ctx_parts = [question or ""]
    for turn in chat_history or []:
        ctx_parts.append(str(turn.get("content") or ""))
    for chunk in chunks:
        ctx_parts.append(chunk.body)
    ctx = " ".join(ctx_parts).lower()

    user_settled = status == "settled" or any(
        w in (question or "").lower()
        for w in ("settled", "settlement", "done", "completed", "already")
    )
    user_pending = status == "pending" or bool(
        re.search(r"\bpending\b", question or "", re.I)
    )

    errors: list[str] = []
    if user_settled and _PENDING_CLAIM.search(text):
        errors.append("STATUS_CONTRADICTION:pending")
    if user_pending and not user_settled and _SETTLED_CLAIM.search(text):
        # Only flag if evidence also doesn't support settled framing for cancel-closed.
        if "settled" not in ctx and "settlement" not in ctx:
            errors.append("STATUS_CONTRADICTION:settled")
    # Refund-as-guaranteed while settled is a common hallucination.
    if user_settled and re.search(
        r"\bcan\s+get\s+a\s+refund\b|\bwill\s+be\s+refunded\b|\brefund\s+is\s+available\b",
        text,
        re.I,
    ):
        if not re.search(r"\bnot\s+guaranteed\b|\bcannot\b|\bcan'?t\b|\bclosed\b", text, re.I):
            errors.append("UNGROUNDED_REFUND_PROMISE")
    return errors


def _compose_offline(
    domain: str,
    chunks: list[RetrievedChunk],
    *,
    question: str = "",
    chat_history: list[dict[str, str]] | None = None,
    in_scope: bool | None = None,
    status: str | None = None,
) -> PolicyAnswer:
    scoped = (
        in_scope
        if in_scope is not None
        else question_in_policy_scope(question, chat_history=chat_history)
    )
    if not chunks or not scoped:
        return _abstention_answer()

    by_policy = {c.policy_id: c for c in chunks}
    cited: list[str] = []

    if domain == "cancellation":
        p01 = by_policy.get("P01")
        p02 = by_policy.get("P02")
        p03 = by_policy.get("P03")
        q = question.lower()
        settled = status == "settled" or any(
            w in q for w in ("settled", "settlement", "done", "completed", "already")
        )
        parts: list[str] = []
        if settled and p02:
            parts.append(
                "Once an international transfer is settled or completed, it cannot normally "
                f"be cancelled or refunded through the standard process [{p02.policy_id}]."
            )
            cited.append(p02.policy_id)
            if p03:
                parts.append(
                    "A post-settlement recovery request may be raised, but recovery is "
                    f"not guaranteed [{p03.policy_id}]."
                )
                cited.append(p03.policy_id)
        elif p01 and not settled:
            parts.append(
                "An international transfer may be cancelled only while its status is Pending; "
                f"once it has left the bank, standard cancellation is closed [{p01.policy_id}]."
            )
            cited.append(p01.policy_id)
            if p02:
                parts.append(
                    f"After settlement, standard cancellation remains closed [{p02.policy_id}]."
                )
                cited.append(p02.policy_id)
        else:
            if p02:
                parts.append(
                    "A settled international transfer cannot normally be cancelled through the "
                    f"standard process [{p02.policy_id}]."
                )
                cited.append(p02.policy_id)
            if p03:
                parts.append(
                    "The case may be handled with a post-settlement recovery request, which is "
                    f"not guaranteed [{p03.policy_id}]."
                )
                cited.append(p03.policy_id)
            if p01 and not parts:
                parts.append(
                    "An international transfer may be cancelled only while Pending "
                    f"[{p01.policy_id}]."
                )
                cited.append(p01.policy_id)
        if parts:
            return PolicyAnswer(
                answer=" ".join(parts),
                citations=cited,
                confidence="high",
                policy_marker=MARKER,
            )

    if domain == "recovery":
        p03 = by_policy.get("P03") or chunks[0]
        cited.append(p03.policy_id)
        return PolicyAnswer(
            answer=f"{p03.body.rstrip('.')} [{p03.policy_id}].",
            citations=cited,
            confidence="high",
            policy_marker=MARKER,
        )

    if domain == "fraud":
        p05 = by_policy.get("P05") or chunks[0]
        cited.append(p05.policy_id)
        return PolicyAnswer(
            answer=f"{p05.body.rstrip('.')} [{p05.policy_id}].",
            citations=cited,
            confidence="high",
            policy_marker=MARKER,
        )

    if domain == "domestic":
        p04 = by_policy.get("P04") or chunks[0]
        cited.append(p04.policy_id)
        return PolicyAnswer(
            answer=f"{p04.body.rstrip('.')} [{p04.policy_id}].",
            citations=cited,
            confidence="high",
            policy_marker=MARKER,
        )

    # General in-scope: stitch the best overlapping chunks into a short answer.
    q_tokens = {t for t in re.findall(r"[a-z0-9]+", question.lower()) if len(t) > 2}
    picked: list[RetrievedChunk] = []
    seen_policies: set[str] = set()
    for chunk in chunks:
        body_tokens = {t for t in re.findall(r"[a-z0-9]+", chunk.body.lower()) if len(t) > 2}
        if not (q_tokens & body_tokens):
            continue
        if chunk.policy_id in seen_policies:
            continue
        picked.append(chunk)
        seen_policies.add(chunk.policy_id)
        if len(picked) >= 2:
            break
    if not picked:
        return _abstention_answer()
    sentences = [f"{c.body.rstrip('.')} [{c.policy_id}]" for c in picked]
    return PolicyAnswer(
        answer=". ".join(sentences) + ".",
        citations=[c.policy_id for c in picked],
        confidence="high" if len(picked) > 1 or picked[0].score >= 3 else "medium",
        policy_marker=MARKER,
    )


def _extract_json_object(text: str) -> dict[str, Any] | None:
    """Parse a JSON object from model output (raw or fenced)."""
    raw = (text or "").strip()
    if not raw:
        return None
    candidates = [raw]
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", raw, re.DOTALL | re.IGNORECASE)
    if fence:
        candidates.insert(0, fence.group(1))
    brace = re.search(r"\{.*\}", raw, re.DOTALL)
    if brace:
        candidates.append(brace.group(0))
    for candidate in candidates:
        try:
            parsed = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            return parsed
    return None


def _chat_completion(
    *,
    base: str,
    key: str,
    model: str,
    prompt: str,
    use_json_mode: bool,
    max_tokens: int,
    timeout_sec: int,
) -> str | None:
    body: dict[str, Any] = {
        "model": model,
        "temperature": 0,
        "max_tokens": max_tokens,
        "messages": [
            {
                "role": "system",
                "content": (
                    "Bank policy assistant. Reply with one JSON object only "
                    "(no markdown). Keys: answer, citations, confidence, "
                    "requires_escalation, policy_marker, insufficient_evidence. "
                    "Cite evidence policies as [Pxx]. Do not invent status or amounts."
                ),
            },
            {"role": "user", "content": prompt},
        ],
    }
    if use_json_mode:
        body["response_format"] = {"type": "json_object"}
    payload = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(
        f"{base}/chat/completions",
        data=payload,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {key}",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return data["choices"][0]["message"]["content"]


def _normalize_gateway_payload(parsed: dict[str, Any]) -> dict[str, Any]:
    """Coerce Ollama/small-model quirks into PolicyAnswer fields."""
    out = dict(parsed)
    conf = out.get("confidence")
    if isinstance(conf, (int, float)):
        if conf >= 80:
            out["confidence"] = "high"
        elif conf >= 50:
            out["confidence"] = "medium"
        elif conf > 0:
            out["confidence"] = "low"
        else:
            out["confidence"] = "none"
    elif isinstance(conf, str):
        lowered = conf.strip().lower()
        if lowered not in {"high", "medium", "low", "none"}:
            out["confidence"] = "medium"
    else:
        out["confidence"] = "medium"

    cites = out.get("citations", [])
    if isinstance(cites, str):
        cites = [cites]
    if not isinstance(cites, list):
        cites = []
    cleaned: list[str] = []
    for raw in cites:
        text = str(raw).strip()
        if not text:
            continue
        # Models often paste "P02 | chunk | score=..." — keep the policy id only.
        match = re.search(r"\b(P\d{2})\b", text, re.IGNORECASE)
        if match:
            pid = match.group(1).upper()
            if pid not in cleaned:
                cleaned.append(pid)
        elif text not in cleaned:
            cleaned.append(text)
    # Always harvest [Pxx] from the answer text into citations.
    answer_text = str(out.get("answer") or "")
    for match in re.finditer(r"\[(P\d{2})\]", answer_text, re.IGNORECASE):
        pid = match.group(1).upper()
        if pid not in cleaned:
            cleaned.append(pid)
    out["citations"] = cleaned

    # Models sometimes put a policy id in policy_marker — force contract marker.
    out["policy_marker"] = MARKER

    if "insufficient_evidence" not in out:
        out["insufficient_evidence"] = False
    if "requires_escalation" not in out:
        out["requires_escalation"] = False
    if "answer" not in out or out["answer"] is None:
        out["answer"] = ""
    else:
        out["answer"] = str(out["answer"])
    return out


def _is_ollama(base: str) -> bool:
    return "11434" in base or "ollama" in base.lower()


def _gateway_generate(prompt: str) -> PolicyAnswer | None:
    """Call OpenAI-compatible chat (OpenAI, Ollama /v1, vLLM)."""
    settings = get_settings()
    base = (getattr(settings, "llm_base_url", None) or "").rstrip("/")
    key = getattr(settings, "llm_api_key", None) or ""
    if not base or not key:
        return None
    model = getattr(settings, "chat_model", None) or "llama3.2:latest"
    max_tokens = int(getattr(settings, "chat_max_tokens", 350) or 350)
    timeout_sec = int(getattr(settings, "chat_timeout_sec", 120) or 120)

    # Ollama often rejects/ignores response_format — skip JSON mode to avoid a
    # full failed generation before the real attempt.
    modes = (False,) if _is_ollama(base) else (True, False)
    for use_json_mode in modes:
        try:
            content = _chat_completion(
                base=base,
                key=key,
                model=model,
                prompt=prompt,
                use_json_mode=use_json_mode,
                max_tokens=max_tokens,
                timeout_sec=timeout_sec,
            )
            parsed = _extract_json_object(content or "")
            if parsed is None:
                continue
            normalized = _normalize_gateway_payload(parsed)
            return PolicyAnswer.model_validate(normalized)
        except (
            urllib.error.URLError,
            TimeoutError,
            json.JSONDecodeError,
            KeyError,
            IndexError,
            TypeError,
            ValueError,
        ):
            continue
    return None


def generate_answer(
    question: str,
    chunks: list[RetrievedChunk],
    *,
    chat_history: list[dict[str, str]] | None = None,
    query_plan: QueryPlan | None = None,
) -> tuple[PolicyAnswer, dict[str, Any]]:
    """Return validated PolicyAnswer plus generation trace fields."""
    plan = query_plan
    domain = (
        plan.domain
        if plan is not None
        else classify_question(question, chat_history=chat_history)
    )
    in_scope = (
        plan.in_scope
        if plan is not None
        else question_in_policy_scope(question, chat_history=chat_history)
    )
    status = plan.status if plan is not None else None
    # Prefer the resolved/continuation question so the model keeps case context.
    ask_text = (
        (plan.resolved_question if plan and plan.resolved_question else question)
        or question
    )
    # Do not feed unrelated chunks into the model for off-topic questions.
    evidence = chunks if in_scope else []
    prompt = build_prompt(ask_text, evidence, chat_history=chat_history)
    finish_reason = "stop"
    model = MODEL_PROFILE_OFFLINE
    sampling = "deterministic · no gateway"
    source = "offline"
    errors: list[str] = []

    retrieved_ids = {c.policy_id for c in evidence}

    def _offline() -> PolicyAnswer:
        return _compose_offline(
            domain,
            evidence,
            question=ask_text,
            chat_history=chat_history,
            in_scope=in_scope,
            status=status,
        )

    if not in_scope:
        answer = _abstention_answer()
        finish_reason = "out_of_scope"
        errors = validate_policy_answer(answer, retrieved_policy_ids=retrieved_ids)
    elif not evidence:
        answer = _offline()
        errors = validate_policy_answer(answer, retrieved_policy_ids=retrieved_ids)
    else:
        # Fast path: skip the LLM when offline compose already has a grounded answer.
        settings = get_settings()
        if bool(getattr(settings, "rag_fast_path", False)) and domain != "general":
            fast = _offline()
            fast_errors = validate_policy_answer(
                fast, retrieved_policy_ids=retrieved_ids
            )
            ground = grounding_errors(
                fast,
                question=ask_text,
                chat_history=chat_history,
                chunks=evidence,
                status=status,
            )
            if (
                not fast_errors
                and not ground
                and not fast.insufficient_evidence
                and fast.confidence in {"high", "medium"}
                and fast.citations
            ):
                answer = fast
                finish_reason = "fast_path"
                errors = []
                trace = {
                    "domain": domain,
                    "in_scope": in_scope,
                    "prompt_version": PROMPT_VERSION,
                    "prompt": prompt,
                    "model": MODEL_PROFILE_OFFLINE,
                    "sampling": "deterministic · fast_path",
                    "generation_source": "offline_fast",
                    "finish_reason": finish_reason,
                    "validator_errors": [],
                    "validator_verdict": "pass",
                }
                return answer, trace

        answer = _gateway_generate(prompt)
        if answer is not None:
            source = "gateway"
            model = getattr(get_settings(), "chat_model", None) or "gateway-chat"
            sampling = "temperature=0"
            if answer.insufficient_evidence or not in_scope:
                answer = _abstention_answer()
                finish_reason = (
                    "out_of_scope" if not in_scope else "insufficient_evidence"
                )
                errors = []
            else:
                errors = validate_policy_answer(
                    answer, retrieved_policy_ids=retrieved_ids
                )
                ground = grounding_errors(
                    answer,
                    question=ask_text,
                    chat_history=chat_history,
                    chunks=evidence,
                    status=status,
                )
                if ground:
                    errors.extend(ground)
                if errors:
                    answer = _offline()
                    source = "offline_fallback"
                    model = MODEL_PROFILE_OFFLINE
                    sampling = "deterministic · gateway rejected"
                    finish_reason = f"gateway_validator_reject:{','.join(errors)}"
                    errors = validate_policy_answer(
                        answer, retrieved_policy_ids=retrieved_ids
                    )
        else:
            answer = _offline()
            errors = validate_policy_answer(answer, retrieved_policy_ids=retrieved_ids)

    if errors and source != "offline_fallback":
        answer = _abstention_answer()
        finish_reason = f"validator_reject:{','.join(errors)}"

    # Enforce exact abstention string when flagged.
    if answer.insufficient_evidence or not evidence:
        answer = _abstention_answer()
        if finish_reason == "stop":
            finish_reason = (
                "out_of_scope" if not in_scope else "insufficient_evidence"
            )

    final_errors = validate_policy_answer(
        answer, retrieved_policy_ids={c.policy_id for c in evidence}
    )
    ground_final = grounding_errors(
        answer,
        question=ask_text,
        chat_history=chat_history,
        chunks=evidence,
        status=status,
    )
    if ground_final and not answer.insufficient_evidence and evidence:
        # Last-resort grounded rewrite if a bad answer slipped through.
        answer = _offline()
        source = "offline_fallback"
        finish_reason = f"grounding_reject:{','.join(ground_final)}"
        final_errors = validate_policy_answer(
            answer, retrieved_policy_ids={c.policy_id for c in evidence}
        )

    trace = {
        "domain": domain,
        "in_scope": in_scope,
        "prompt_version": PROMPT_VERSION,
        "prompt": prompt,
        "model": model,
        "sampling": sampling,
        "generation_source": source,
        "finish_reason": finish_reason,
        "validator_errors": final_errors,
        "validator_verdict": "pass" if not final_errors else "fail",
        "resolved_question": ask_text,
    }
    return answer, trace


_CITATION = re.compile(r"\[(P\d{2})\]")


def answer_html(text: str) -> str:
    def replace(match: re.Match[str]) -> str:
        policy = match.group(1)
        return (
            f'<a class="assistant-cite" href="#evidence-{policy}" '
            f'data-testid="cite-{policy}">[{policy}]</a>'
        )

    return _CITATION.sub(replace, text)
