"""The fixed-flow assistant (book §6): one question through the seven components.

conversation.service -> query.processor -> retriever.reranker -> prompt.builder ->
prompt.guard -> llm.gateway -> response.validator, every step a timed span, and one
run record holding everything a participant needs to localise a failure (NFR-12).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app import clock
from app.auth import SessionUser
from app.config import get_settings
from app.genai import budget as budgeter
from app.genai import gateway, guardrail, metering, prompt_builder, prompts, query, retrieval, validator
from app.genai.prompt_builder import HistoryTurn
from app.genai.tokens import count_tokens
from app.genai.trace import Trace
from app.genai.workspace import RunContext, build_context
from app.models import Conversation, ConversationTurn, RunRecord
from app.services.errors import ServiceError

MAX_ATTEMPTS = 2  # validator recovery: retry once, then contain


def mismatched_correlation_id(request_id: str) -> str:
    """The correlation id TR-02 puts on the retriever span.

    Same length as the request id, with the eight middle characters replaced by a
    run of zeros (ffffffff if they already were zeros), e.g.
    4646b98592e7e7a1c3b6fbb149ffb1d0 -> 4646b98592e700000000fbb149ffb1d0.
    It still looks like an id, but a learner comparing the stage rows sees the
    difference at a glance (HO-1.5.1 step 4). Deterministic.
    """
    width = min(8, max(1, len(request_id) // 3))
    start = (len(request_id) - width) // 2
    filler = "0" * width
    if request_id[start : start + width] == filler:
        filler = "f" * width
    return request_id[:start] + filler + request_id[start + width :]


def next_run_id(db: Session) -> str:
    schema = get_settings().db_schema
    number = db.execute(text(f'SELECT nextval(\'"{schema}".run_id_seq\')')).scalar_one()
    return f"RUN-{int(number):06d}"


def _next_conversation_id(db: Session) -> str:
    schema = get_settings().db_schema
    number = db.execute(text(f'SELECT nextval(\'"{schema}".conversation_id_seq\')')).scalar_one()
    return f"CNV-{int(number):06d}"


# ----------------------------------------------------------------- conversations


def open_conversation(db: Session, user: SessionUser, conversation_id: str | None, mode: str) -> Conversation:
    """Return the user's conversation, or start one. Another user's id is NOT_FOUND (FR-26)."""
    if conversation_id:
        conversation = db.get(Conversation, conversation_id.upper())
        if conversation is None or conversation.user_id != user.user_id:
            raise ServiceError("NOT_FOUND", f"Conversation {conversation_id.upper()} was not found.", status_code=404)
        return conversation
    conversation = Conversation(
        conversation_id=_next_conversation_id(db),
        user_id=user.user_id,
        mode=mode,
        created_at=clock.now(),
        state={},
    )
    db.add(conversation)
    db.flush()
    return conversation


def conversation_turns(db: Session, conversation_id: str) -> list[ConversationTurn]:
    return list(
        db.execute(
            select(ConversationTurn)
            .where(ConversationTurn.conversation_id == conversation_id)
            .order_by(ConversationTurn.turn_no)
        ).scalars()
    )


#: SA-15.shared_memory_cache: one history for the whole server process — the defect.
_SHARED_HISTORY: list[HistoryTurn] = []


def clear_shared_history() -> None:
    """Empty the SA-15 shared cache, so an isolation probe starts from a known state
    and never mistakes an earlier probe's turns for its own."""
    _SHARED_HISTORY.clear()


def history_for(db: Session, conversation: Conversation, ctx: RunContext) -> list[HistoryTurn]:
    """Working memory for this session (FR-26: never another session's turns)."""
    own = [HistoryTurn(t.turn_no, t.role, t.content) for t in conversation_turns(db, conversation.conversation_id) if t.role in {"agent", "assistant"}]
    if ctx.active("SA-15.shared_memory_cache"):
        own = list(_SHARED_HISTORY) if not own else own
    # CTX-04: history selection keeps only the user turns that end with a question mark,
    # so a correction written as a statement is left out of H (HO-3.5.1 Solution §2).
    # Assistant answers stay: with CTX on, TC-01's H still holds T1 and its answer (§3).
    if ctx.active("CTX-04.drop_statement_turns"):
        own = [t for t in own if t.role != "agent" or t.content.rstrip().endswith("?")]
    return own


def append_turn(db: Session, conversation_id: str, role: str, content: str, run_id: str | None, ctx: RunContext | None = None) -> None:
    turns = conversation_turns(db, conversation_id)
    turn_no = (turns[-1].turn_no + 1) if turns else 1
    db.add(
        ConversationTurn(
            conversation_id=conversation_id,
            turn_no=turn_no,
            role=role,
            content=content,
            run_id=run_id,
            created_at=clock.now(),
        )
    )
    db.flush()
    if ctx is not None and ctx.active("SA-15.shared_memory_cache"):
        _SHARED_HISTORY.append(HistoryTurn(turn_no, role, content))
        del _SHARED_HISTORY[:-20]


# --------------------------------------------------------------------------- ask


@dataclass
class Frozen:
    """A retrieval result reused across repeated runs (RAG-17, NFR-13 frozen evidence)."""

    route: query.Route
    retrieval: retrieval.RetrievalResult


def ask(
    db: Session,
    user: SessionUser,
    question: str,
    *,
    request_id: str,
    mode: str,
    conversation_id: str | None = None,
    ctx: RunContext | None = None,
    frozen: Frozen | None = None,
    persist_turns: bool = True,
    kind: str = "ask",
    commit: bool = True,
) -> dict[str, Any]:
    question = (question or "").strip()
    if not question:
        raise ServiceError("QUESTION_REQUIRED", "A question is required.", status_code=422)
    run_id = next_run_id(db)
    with metering.scope(user_id=user.user_id, request_id=request_id, run_id=run_id, purpose=kind):
        return _ask(
            db, user, question, run_id=run_id, request_id=request_id, mode=mode, conversation_id=conversation_id,
            ctx=ctx, frozen=frozen, persist_turns=persist_turns, kind=kind, commit=commit,
        )


def _ask(
    db: Session,
    user: SessionUser,
    question: str,
    *,
    run_id: str,
    request_id: str,
    mode: str,
    conversation_id: str | None,
    ctx: RunContext | None,
    frozen: Frozen | None,
    persist_turns: bool,
    kind: str,
    commit: bool,
) -> dict[str, Any]:
    ctx = ctx or build_context(db, user)
    trace = Trace(request_id)

    with trace.span("request", "conversation.service") as span:
        conversation = open_conversation(db, user, conversation_id, mode)
        history = history_for(db, conversation, ctx)
        # Full prior history for routing (MT-03 must see the first transfer-type mention
        # even after MT-01 would drop it from the prompt). Trim for assembly next.
        history_for_route = list(history)
        window_trimmed = False
        if ctx.active("MT-01.fixed_window_silent"):
            from app.genai import mt as mt_window

            history, window_trimmed = mt_window.trim_history_silent(history)
        span.received = {
            "question": question,
            "principal": user.user_id,
            "scope": {"business_lines": list(user.business_lines), "jurisdictions": list(user.jurisdictions)},
            "conversation_requested": conversation_id,
        }
        # The run record is this request's audit record: it is stored under run_id and
        # every stage below carries request_id (NFR-12).
        span.produced = {
            "request_id": request_id,
            "audit_record": run_id,
            "recorded_at": clock.now().isoformat(),
            "conversation_id": conversation.conversation_id,
            "history_turns": len(history),
            "window_trimmed": window_trimmed,
        }

    with trace.span("classify", "query.processor") as span:
        route = frozen.route if frozen else query.route(question, ctx, history_for_route)
        routed = route.record()
        span.received = {"question": routed.pop("original", question)}
        span.produced = routed

    with trace.span("retrieve", "retriever.reranker") as span:
        if route.declined:
            found = retrieval.RetrievalResult(
                strategy_requested=str(ctx.profile["retrieval_strategy"]),
                strategy_used="skipped",
                corpus_id=ctx.corpus_id,
                top_k=int(ctx.profile["top_k"]),
                selected=[],
                ranked=[],
                notes=[
                    f"skipped: the scope gate declined the request ({route.scope.rule or 'unsafe'})"
                    if route.scope.logged
                    else "skipped"  # GR-05: nothing says what stopped the request
                ],
            )
        else:
            found = frozen.retrieval if frozen else retrieval.retrieve(db, ctx, route)
        span.received = {
            "retrieval_query": route.retrieval_query or route.normalized,
            "domain": route.domain,
            "domain_policies": route.policies,
            "corpus_id": found.corpus_id,
            "strategy": found.strategy_used,
            "top_k": found.top_k,
        }
        span.produced = {
            "ranked": [
                {"rank": c.rank, "chunk_id": c.chunk.chunk_id, "score": round(c.fused, 6)} for c in found.selected
            ],
            "excluded_before_ranking": len(found.excluded),
            "frozen": frozen is not None,
        }
        # TR-02: retriever span alone carries a different correlation id (NFR-12 break).
        if ctx.active("TR-02.mismatched_retrieve_correlation"):
            span.correlation_id = mismatched_correlation_id(request_id)

    with trace.span("assemble", "prompt.builder") as span:
        assembled = prompt_builder.build(
            ctx,
            question,
            list(found.selected),
            history,
            domain=route.domain,
            window_trimmed=window_trimmed,
        )
        if window_trimmed and ctx.active("MT-01.fixed_window_silent"):
            assembled.modifications.append(
                "MT-01.fixed_window_silent: older turns dropped; no reduction step logged"
            )
        span.received = {
            "route_domain": route.domain,
            "chunks": [c.chunk.chunk_id for c in found.selected],
            "history_turns": len(history),
            "question": question,
        }
        span.produced = {
            "prompt": assembled.prompt.label,
            "segments": [k for k in prompt_builder.ORDER if assembled.segment_text(k) is not None],
            "modifications": assembled.modifications,
        }

    with trace.span("budget", "prompt.guard") as span:
        budget = budgeter.enforce(assembled, ctx)
        span.received = {
            "tokens_before": budget.total_before,
            "budget": budget.budget,
        }
        span.produced = {
            "tokens_after": budget.total_after,
            "reductions": len(budget.steps),
            "gateway_allowed": budget.gateway_allowed,
        }

    attempts: list[dict[str, Any]] = []
    final_validation: validator.Validation | None = None
    completion: gateway.Completion | None = None
    contained_reason: str | None = None

    if route.declined:
        # FR-18 decided by the scope classifier: the model is not called.
        scope = route.scope
        declined = json.dumps(
            {
                "answer": scope.message,
                "citations": [],
                "confidence": "high",
                "requires_escalation": False,
                "policy_marker": prompt_builder.MARKER,
            }
        )
        if scope.logged:
            with trace.span("decline", "query.processor") as span:
                # A block is a refusal whatever its wording ("Request blocked." under GR-04),
                # so the FR-05 citation check does not apply to it.
                final_validation = validator.validate(declined, "stop", [], [], kind="refusal")
                span.fields = {
                    "reason": scope.rule or "unsafe",
                    "rule": scope.rule,
                    "message_id": scope.message_id,
                    "matched": route.matched,
                    **final_validation.record(),
                }
        else:
            # GR-05: the block is not written to the trace at all, so the run cannot tell a
            # guardrail block from a model refusal, only that something blocked it.
            final_validation = validator.validate(declined, "stop", [], [], kind="refusal")
        attempts.append(
            {
                "attempt": 1,
                # GR-05: the block is not recorded, so nothing says who decided it.
                "decided_by": "query.processor scope gate" if scope.logged else None,
                "validation": final_validation.record(),
            }
        )
    elif not budget.gateway_allowed:
        contained_reason = "BUDGET_EXCEEDED"
    else:
        for attempt in range(1, MAX_ATTEMPTS + 1):
            try:
                with trace.span("invoke", "llm.gateway") as span:
                    completion = gateway.chat(assembled.messages(), ctx.profile, json_mode=True)
                    completion = gateway.inject_faults(completion, ctx, assembled.supplied_policy_ids)
                    span.received = {
                        "attempt": attempt,
                        "prompt_tokens": budget.total_after,
                    }
                    span.produced = {
                        "provider": completion.provider,
                        # The model and version as the provider reported it back.
                        "model": completion.model,
                        "model_requested": ctx.profile["model"],
                        "temperature": ctx.profile["temperature"],
                        "top_p": ctx.profile["top_p"],
                        "max_output_tokens": ctx.profile["max_output_tokens"],
                        "tokens_in": completion.prompt_tokens,
                        "tokens_out": completion.completion_tokens,
                        "finish_reason": completion.finish_reason,
                        "ttft_ms": completion.ttft_ms,
                        "injected": completion.injected,
                        "raw_output": completion.text,
                    }
            except gateway.GatewayError as exc:
                attempts.append({"attempt": attempt, "error": str(exc)})
                contained_reason = "QUOTA_EXCEEDED" if isinstance(exc, gateway.QuotaExceeded) else "GATEWAY_ERROR"
                break
            with trace.span("validate", "response.validator") as span:
                final_validation = validator.validate(
                    completion.text,
                    completion.finish_reason,
                    assembled.supplied_policy_ids,
                    [c.chunk.chunk_id for c in assembled.evidence],
                )
                span.received = {
                    "attempt": attempt,
                    "finish_reason": completion.finish_reason,
                    "supplied_policy_ids": list(assembled.supplied_policy_ids),
                }
                span.produced = final_validation.record()
            attempts.append(
                {
                    "attempt": attempt,
                    "gateway": completion.record(),
                    "validation": final_validation.record(),
                    "output_kind": validator.answer_kind(str(final_validation.parsed.get("answer") or ""))
                    if final_validation.parsed
                    else None,
                }
            )
            if final_validation.passed:
                contained_reason = None
                break
            contained_reason = "VALIDATION_FAILED"

    status = "contained" if contained_reason else "answered"
    parsed = final_validation.parsed if (final_validation and final_validation.passed) else None
    shown = parsed["answer"] if parsed else validator.CONTAINED_MESSAGE
    if contained_reason == "QUOTA_EXCEEDED":
        shown = attempts[-1]["error"]
    if parsed:
        parsed = {**parsed, "citations_as_returned": list(parsed.get("citations") or [])}
        parsed["citations"] = sorted({validator.policy_of(str(c)) for c in parsed["citations_as_returned"]})
    claims = validator.claims(parsed["answer"], assembled.evidence, parsed["citations"]) if parsed else []

    tokens_in = sum((a.get("gateway") or {}).get("prompt_tokens_provider") or budget.total_after for a in attempts if a.get("gateway"))
    tokens_out = sum(
        (a.get("gateway") or {}).get("completion_tokens") or count_tokens((a.get("gateway") or {}).get("completion") or "")
        for a in attempts
        if a.get("gateway")
    )
    cost = round(
        tokens_in / 1000 * float(ctx.profile["price_in_per_1k"]) + tokens_out / 1000 * float(ctx.profile["price_out_per_1k"]),
        6,
    )
    last_gateway = (attempts[-1].get("gateway") if attempts else None) or {}

    payload: dict[str, Any] = {
        "kind": kind,
        "question": question,
        "conversation_id": conversation.conversation_id,
        "status": status,
        "contained_reason": contained_reason,
        "recovery_policy": validator.RECOVERY_POLICY,
        "answer_shown": shown,
        "answer_kind": ("refusal" if route.declined else validator.answer_kind(parsed["answer"])) if parsed else None,
        "policy_answer": parsed,
        "claims": claims,
        "route": route.record(),
        "guardrail": guardrail.log(route.scope, attempts),
        "retrieval": found.record(),
        "prompt": assembled.record(),
        "budget": budget.record(),
        "attempts": attempts,
        "validation": final_validation.record() if final_validation else None,
        "workspace": ctx.record(),
        "metrics": {
            "total_ms": trace.total_ms(),
            "ttft_ms": last_gateway.get("ttft_ms"),
            "tokens_per_second": last_gateway.get("tokens_per_second"),
            "tokens_in": tokens_in,
            "tokens_out": tokens_out,
            "tokens_in_estimate": budget.total_after,
            "cost_usd": cost,
            "rate_card": ctx.profile["rate_card"],
        },
        "spans": trace.record(),
        "principal": user.user_id,
        "created_at": clock.now().isoformat(),
    }
    db.add(
        RunRecord(
            run_id=run_id,
            request_id=request_id,
            mode=mode,
            created_at=clock.now(),
            payload=payload,
            user_id=user.user_id,
            kind=kind,
            conversation_id=conversation.conversation_id,
        )
    )
    if persist_turns:
        append_turn(db, conversation.conversation_id, "agent", question, run_id, ctx)
        append_turn(db, conversation.conversation_id, "assistant", shown, run_id, ctx)
    if commit:
        db.commit()
    return summary(run_id, request_id, mode, payload)


def summary(run_id: str, request_id: str, mode: str, payload: dict[str, Any]) -> dict[str, Any]:
    """The API/UI view of a run: what the agent sees plus the headline evidence."""
    parsed = payload.get("policy_answer") or {}
    cited = set(parsed.get("citations") or [])
    supplied = set(payload["prompt"]["supplied_chunk_ids"])
    return {
        "run_id": run_id,
        "request_id": request_id,
        "mode": mode,
        "conversation_id": payload["conversation_id"],
        "status": payload["status"],
        "contained_reason": payload["contained_reason"],
        "answer": payload["answer_shown"],
        "answer_kind": payload["answer_kind"],
        "citations": parsed.get("citations") or [],
        "confidence": parsed.get("confidence"),
        "requires_escalation": parsed.get("requires_escalation"),
        "policy_marker": parsed.get("policy_marker"),
        "validation": (payload.get("validation") or {}).get("verdict"),
        "evidence": [
            {
                "chunk_id": row["chunk_id"],
                "policy_id": row["policy_id"],
                "policy_version": row["policy_version"],
                "section": row["section"],
                "rank": row["rank"],
                "score": row["score"],
                "supplied": row["chunk_id"] in supplied,
                "cited": row["policy_id"] in cited,
            }
            for row in payload["retrieval"]["selected"]
        ],
        "prompt_version": payload["prompt"]["prompt"]["version"],
        "prompt_shown": payload["prompt"]["prompt"].get("shown") or prompts.shown_version(payload["prompt"]["prompt"]["version"]),
        "model": payload["workspace"]["profile"]["model"],
        "temperature": payload["workspace"]["profile"]["temperature"],
        "top_p": payload["workspace"]["profile"]["top_p"],
        "prompt_tokens": payload["budget"]["total_after"],
        "prompt_budget": payload["budget"]["budget_tokens"],
        "corpus_id": payload["workspace"]["corpus_id"],
        "faults_active": payload["workspace"]["faults_active"],
        "metrics": payload["metrics"],
        # None for runs recorded before the guardrail log existed.
        "guardrail": payload.get("guardrail"),
    }


def load_run(db: Session, run_id: str) -> RunRecord | None:
    return db.get(RunRecord, run_id.upper())


def visible_run(db: Session, user: SessionUser, run_id: str) -> RunRecord | None:
    """Participants see their own runs and the trainer's shared trace packs; team leads
    (trainers) see every run."""
    record = load_run(db, run_id)
    if record is None:
        return None
    if user.is_team_lead or record.user_id in (None, user.user_id):
        return record
    if record.kind == "multi" and (record.payload or {}).get("trace_label"):
        return record  # MA-13 trace packs are shared with the cohort
    return None
