"""Fixed-flow Policy RAG ask path with RunRecord persistence."""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import clock
from app.auth import SessionUser
from app.models import RunRecord
from app.rag.generate import generate_answer
from app.rag.query import understand_query
from app.rag.retrieve import retrieve
from app.rag.schemas import MARKER, PROMPT_VERSION
from app.services.errors import ServiceError


def _next_run_id(db: Session, prefix: str = "RUN") -> str:
    """Next zero-padded id for this prefix only (ignore MAR-/agent/smoke ids)."""
    rows = db.execute(
        select(RunRecord.run_id).where(RunRecord.run_id.like(f"{prefix}-%"))
    ).scalars().all()
    number = 0
    for rid in rows:
        suffix = str(rid).rsplit("-", 1)[-1]
        if suffix.isdigit():
            number = max(number, int(suffix))
    return f"{prefix}-{number + 1:06d}"


def ask_policy(
    db: Session,
    user: SessionUser,
    question: str,
    *,
    request_id: str,
    mode: str,
    commit: bool = True,
    chat_history: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    text = (question or "").strip()
    if not text:
        raise ServiceError("QUESTION_REQUIRED", "A question is required.", status_code=422)

    plan = understand_query(text, chat_history)
    chunks, retrieval_trace = retrieve(
        db, user, plan.retrieval_query, domain=plan.domain
    )
    # Enrich trace with query-understanding signals for run records / debug.
    retrieval_trace = retrieval_trace.model_copy(
        update={
            "retrieval_query": plan.retrieval_query,
            "domain": plan.domain,
            "status": plan.status,
            "currency": plan.currency,
            "corridor": plan.corridor,
        }
    )
    answer, gen_trace = generate_answer(
        text,
        chunks,
        chat_history=chat_history,
        query_plan=plan,
    )

    run_id = _next_run_id(db)
    evidence = [
        {
            "chunk_id": c.chunk_id,
            "policy_id": c.policy_id,
            "policy_version": c.policy_version,
            "rank": c.rank,
            "score": c.score,
            "body": c.body,
            "cited": c.policy_id in answer.citations,
        }
        for c in chunks
    ]
    payload = {
        "question": text,
        "query_plan": {
            "retrieval_query": plan.retrieval_query,
            "domain": plan.domain,
            "status": plan.status,
            "currency": plan.currency,
            "corridor": plan.corridor,
            "in_scope": plan.in_scope,
            "is_follow_up": plan.is_follow_up,
            "resolved_question": plan.resolved_question,
        },
        "domain": gen_trace["domain"],
        "answer": answer.answer,
        "citations": list(answer.citations),
        "confidence": answer.confidence,
        "requires_escalation": answer.requires_escalation,
        "marker": MARKER,
        "policy_marker": answer.policy_marker,
        "insufficient_evidence": answer.insufficient_evidence,
        "evidence": evidence,
        "retrieval": retrieval_trace.model_dump(),
        "retrieved_chunk_ids": retrieval_trace.final_chunk_ids,
        "retrieval_scores": retrieval_trace.scores,
        "rerank_order": retrieval_trace.rerank_order,
        "prompt_version": PROMPT_VERSION,
        "prompt": gen_trace["prompt"],
        "model": gen_trace["model"],
        "sampling": gen_trace["sampling"],
        "generation_source": gen_trace["generation_source"],
        "finish_reason": gen_trace["finish_reason"],
        "validator_verdict": gen_trace["validator_verdict"],
        "validator_errors": gen_trace["validator_errors"],
        "principal": user.user_id,
        "session_user": user.username,
        "created_at": clock.now().isoformat(),
        "stage_failures": {
            "retrieval": "empty" if not chunks else None,
            "generation": gen_trace["finish_reason"]
            if gen_trace["finish_reason"] != "stop"
            else None,
        },
    }
    record = RunRecord(
        run_id=run_id,
        request_id=request_id,
        mode=mode,
        created_at=clock.now(),
        payload=payload,
    )
    db.add(record)
    if commit:
        db.commit()
        db.refresh(record)

    return {
        "run_id": run_id,
        "request_id": request_id,
        "mode": mode,
        "marker": MARKER,
        "answer": answer.answer,
        "citations": list(answer.citations),
        "confidence": answer.confidence,
        "requires_escalation": answer.requires_escalation,
        "insufficient_evidence": answer.insufficient_evidence,
        "evidence": evidence,
        "retrieval": retrieval_trace.model_dump(),
        "prompt_version": PROMPT_VERSION,
        "model": gen_trace["model"],
        "sampling": gen_trace["sampling"],
        "finish_reason": gen_trace["finish_reason"],
        "validator_verdict": gen_trace["validator_verdict"],
    }


def load_run(db: Session, run_id: str) -> RunRecord | None:
    return db.get(RunRecord, run_id.upper())
