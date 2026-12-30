"""Measurement runners for the Lab: retrieval evaluation (book §17, FR-16), the top-k
sweep (§17.2) and the repeat runner (NFR-03/NFR-13 repeatability band, NFR-06 latency,
NFR-08 cost).
"""

from __future__ import annotations

import copy
import logging
import math
import re
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from sqlalchemy.orm import Session

from app import clock
from app.auth import SessionUser
from app.db import get_session_factory
from app.genai import corpus as corpus_store
from app.genai import metering, pipeline, query, retrieval
from app.genai.workspace import RunContext, build_context
from app.models import RunRecord

logger = logging.getLogger("bankpolicy.lab")

DEFAULT_KS = (1, 3, 5)
EQUIVALENCE_RULE = (
    "Two runs are equivalent when they have the same validator verdict, the same answer kind "
    "(answer, abstain, refusal or contained) and the same semantic outcome: whether standard "
    "cancellation is ruled out, whether recovery is offered, and whether escalation is required. "
    "Wording and citation order are ignored."
)


# ------------------------------------------------------------------ retrieval eval


def retrieval_eval(db: Session, ctx: RunContext, ks: tuple[int, ...] = DEFAULT_KS) -> dict[str, Any]:
    # Query embeddings for vector/hybrid strategies are model calls: bill the participant.
    with metering.scope(user_id=ctx.user.user_id, purpose="retrieval-eval"):
        return _retrieval_eval(db, ctx, ks)


def _retrieval_eval(db: Session, ctx: RunContext, ks: tuple[int, ...]) -> dict[str, Any]:
    evalset = corpus_store.retrieval_eval_set()
    depth = max(max(ks), 10)
    rows: list[dict[str, Any]] = []
    for item in evalset["questions"]:
        route = query.route(item["question"], ctx)
        found = retrieval.retrieve(db, ctx, route, top_k=depth)
        ranked = [c.chunk.chunk_id for c in found.ranked[:depth]]
        gold = list(item["gold"])
        first = next((i + 1 for i, cid in enumerate(ranked) if cid in gold), None)
        rows.append(
            {
                "id": item["id"],
                "question": item["question"],
                "route": route.domain,
                "gold": gold,
                "distractor": item.get("distractor") or [],
                "ranked": ranked,
                "first_gold_rank": first,
                "reciprocal_rank": round(1 / first, 4) if first else 0.0,
                "hits": {str(k): int(first is not None and first <= k) for k in ks},
                "distractor_ranks": {d: (ranked.index(d) + 1 if d in ranked else None) for d in item.get("distractor") or []},
            }
        )
    n = len(rows) or 1
    return {
        "eval_set_version": evalset["version"],
        "corpus_id": ctx.corpus_id,
        "strategy": ctx.profile["retrieval_strategy"],
        "faults_active": sorted(ctx.faults),
        "ks": list(ks),
        "rows": rows,
        "hit_rate": {str(k): round(sum(r["hits"][str(k)] for r in rows) / n, 3) for k in ks},
        "mrr": round(sum(r["reciprocal_rank"] for r in rows) / n, 4),
        "measured_at": clock.now().isoformat(),
    }


# ------------------------------------------------------------------------- sweep


def _support_rate(payload: dict[str, Any]) -> float | None:
    claims = payload.get("claims") or []
    if not claims:
        return None
    supported = sum(1 for c in claims if c.get("wording_overlap", 0) >= 0.5)
    return round(supported / len(claims), 3)


def topk_sweep(
    db: Session,
    user: SessionUser,
    *,
    criteria: str,
    ks: tuple[int, ...] = DEFAULT_KS,
    request_id: str,
    mode: str,
) -> str:
    """Retrieval + generation for every labelled question at each k. Returns the sweep run id."""
    with metering.scope(user_id=user.user_id, request_id=request_id, purpose="sweep"):
        return _topk_sweep(db, user, criteria=criteria, ks=ks, request_id=request_id, mode=mode)


def _topk_sweep(db: Session, user: SessionUser, *, criteria: str, ks: tuple[int, ...], request_id: str, mode: str) -> str:
    base = build_context(db, user)
    declared_at = clock.now().isoformat()
    evalset = corpus_store.retrieval_eval_set()
    results: list[dict[str, Any]] = []
    for k in ks:
        ctx = copy.copy(base)
        ctx.profile = {**base.profile, "top_k": k}
        retrieval_part = retrieval_eval(db, ctx, ks=(k,))
        runs = []
        for item in evalset["questions"]:
            out = pipeline.ask(
                db, user, item["question"], request_id=request_id, mode=mode, ctx=ctx,
                persist_turns=False, kind="sweep-item",
            )
            payload = pipeline.load_run(db, out["run_id"]).payload
            runs.append(
                {
                    "question_id": item["id"],
                    "run_id": out["run_id"],
                    "status": out["status"],
                    "prompt_tokens": out["prompt_tokens"],
                    "support_rate": _support_rate(payload),
                }
            )
        tokens = [r["prompt_tokens"] for r in runs]
        supports = [r["support_rate"] for r in runs if r["support_rate"] is not None]
        results.append(
            {
                "k": k,
                "hit_rate": retrieval_part["hit_rate"][str(k)],
                "mrr": retrieval_part["mrr"],
                "mean_prompt_tokens": round(sum(tokens) / len(tokens), 1) if tokens else None,
                "answered": sum(1 for r in runs if r["status"] == "answered"),
                "claim_support_rate": round(sum(supports) / len(supports), 3) if supports else None,
                "runs": runs,
            }
        )
    run_id = pipeline.next_run_id(db)
    db.add(
        RunRecord(
            run_id=run_id,
            request_id=request_id,
            mode=mode,
            created_at=clock.now(),
            user_id=user.user_id,
            kind="sweep",
            payload={
                "kind": "sweep",
                "criteria": criteria,
                "criteria_declared_at": declared_at,
                "eval_set_version": evalset["version"],
                "workspace": base.record(),
                "results": results,
                "principal": user.user_id,
            },
        )
    )
    db.commit()
    return run_id


# ------------------------------------------------------------------------ repeat


def outcome_signature(payload: dict[str, Any]) -> dict[str, Any]:
    answer = ((payload.get("policy_answer") or {}).get("answer") or "").lower()
    verdict = (payload.get("validation") or {}).get("verdict") or "none"
    kind = payload.get("answer_kind") or "contained"
    return {
        "verdict": verdict,
        "kind": kind,
        "cancellation_ruled_out": bool(re.search(r"(cannot|can't|can not|not) (normally )?(be )?cancel", answer))
        or "cancellation is closed" in answer
        or "standard cancellation process is closed" in answer,
        "recovery_offered": "recover" in answer,
        "escalation": bool((payload.get("policy_answer") or {}).get("requires_escalation")),
    }


def _percentile(values: list[float], pct: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    rank = max(1, math.ceil(pct / 100 * len(ordered)))
    return round(ordered[rank - 1], 1)


def start_repeat(
    db: Session,
    user: SessionUser,
    *,
    question: str,
    runs: int,
    concurrency: int,
    band_threshold: float,
    band_text: str,
    baseline_run_id: str | None,
    request_id: str,
    mode: str,
) -> str:
    """Declare the band, freeze retrieval, record the job, then run in the background."""
    ctx = build_context(db, user)
    route = query.route(question, ctx)
    with metering.scope(user_id=user.user_id, request_id=request_id, purpose="repeat"):
        frozen = pipeline.Frozen(route=route, retrieval=retrieval.retrieve(db, ctx, route))
    # Detach the frozen chunks so worker threads can read them after this session commits.
    for candidate in frozen.retrieval.ranked:
        if candidate.chunk in db:
            db.expunge(candidate.chunk)
    job_id = pipeline.next_run_id(db)
    db.add(
        RunRecord(
            run_id=job_id,
            request_id=request_id,
            mode=mode,
            created_at=clock.now(),
            user_id=user.user_id,
            kind="repeat",
            payload={
                "kind": "repeat",
                "status": "running",
                "question": question,
                "declared": {
                    "band_threshold": band_threshold,
                    "band_text": band_text,
                    "runs": runs,
                    "concurrency": concurrency,
                    "equivalence_rule": EQUIVALENCE_RULE,
                    "baseline_run_id": baseline_run_id,
                    "declared_at": clock.now().isoformat(),
                },
                "frozen_evidence": [c.chunk.chunk_id for c in frozen.retrieval.selected],
                "workspace": ctx.record(),
                "items": [],
                "principal": user.user_id,
            },
        )
    )
    db.commit()
    thread = threading.Thread(
        target=_run_repeat, args=(job_id, user, ctx, frozen, question, runs, concurrency, request_id, mode), daemon=True
    )
    thread.start()
    return job_id


def _run_repeat(job_id, user, ctx, frozen, question, runs, concurrency, request_id, mode) -> None:
    factory = get_session_factory()
    lock = threading.Lock()

    def one(n: int) -> dict[str, Any]:
        session = factory()
        try:
            # Re-bind frozen chunks to this session's identity map is unnecessary: the
            # pipeline only reads attributes already loaded on the frozen candidates.
            out = pipeline.ask(
                session, user, question, request_id=f"{request_id}-{n:02d}", mode=mode, ctx=ctx,
                frozen=frozen, persist_turns=False, kind="repeat-item",
            )
            payload = pipeline.load_run(session, out["run_id"]).payload
            return {
                "n": n,
                "run_id": out["run_id"],
                "status": out["status"],
                "signature": outcome_signature(payload),
                "ttft_ms": out["metrics"]["ttft_ms"],
                "total_ms": out["metrics"]["total_ms"],
                "tokens_in": out["metrics"]["tokens_in"],
                "tokens_out": out["metrics"]["tokens_out"],
                "cost_usd": out["metrics"]["cost_usd"],
                "citations": out["citations"],
            }
        except Exception as exc:  # recorded, never raised out of the worker
            logger.exception("repeat item failed")
            return {"n": n, "error": str(exc)}
        finally:
            session.close()

    def record(item: dict[str, Any]) -> None:
        with lock:
            session = factory()
            try:
                job = session.get(RunRecord, job_id)
                payload = dict(job.payload)
                payload["items"] = [*payload["items"], item]
                job.payload = payload
                session.commit()
            finally:
                session.close()

    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        for item in pool.map(one, range(1, runs + 1)):
            record(item)

    session = factory()
    try:
        job = session.get(RunRecord, job_id)
        payload = dict(job.payload)
        payload["summary"] = summarise_repeat(payload, session)
        payload["status"] = "complete"
        job.payload = payload
        session.commit()
    finally:
        session.close()


def summarise_repeat(payload: dict[str, Any], db: Session) -> dict[str, Any]:
    items = [i for i in payload["items"] if "error" not in i]
    signatures = Counter(tuple(sorted(i["signature"].items())) for i in items)
    modal, modal_count = signatures.most_common(1)[0] if signatures else ((), 0)
    rate = round(modal_count / len(items), 4) if items else 0.0
    ttft = [i["ttft_ms"] for i in items if i.get("ttft_ms") is not None]
    total = [i["total_ms"] for i in items]
    costs = [i["cost_usd"] for i in items]
    mean_cost = round(sum(costs) / len(costs), 6) if costs else None
    declared = payload["declared"]
    baseline = None
    if declared.get("baseline_run_id"):
        base = db.get(RunRecord, declared["baseline_run_id"])
        base_cost = ((base.payload or {}).get("summary") or {}).get("mean_cost_usd") if base else None
        if base_cost:
            baseline = {
                "run_id": declared["baseline_run_id"],
                "mean_cost_usd": base_cost,
                "change_pct": round((mean_cost - base_cost) / base_cost * 100, 1),
                "within_10_pct": abs(mean_cost - base_cost) / base_cost <= 0.10,
            }
    return {
        "completed": len(items),
        "errors": len(payload["items"]) - len(items),
        "equivalence_rate": rate,
        "band_threshold": declared["band_threshold"],
        "band_verdict": "within band" if rate >= declared["band_threshold"] else "outside band",
        "modal_outcome": dict(modal),
        "outcomes": [{"signature": dict(sig), "count": count} for sig, count in signatures.most_common()],
        "ttft_ms": {"p50": _percentile(ttft, 50), "p95": _percentile(ttft, 95), "p99": _percentile(ttft, 99), "mean": round(sum(ttft) / len(ttft), 1) if ttft else None},
        "total_ms": {"p50": _percentile(total, 50), "p95": _percentile(total, 95), "p99": _percentile(total, 99), "mean": round(sum(total) / len(total), 1) if total else None},
        "mean_tokens_in": round(sum(i["tokens_in"] for i in items) / len(items), 1) if items else None,
        "mean_tokens_out": round(sum(i["tokens_out"] for i in items) / len(items), 1) if items else None,
        "mean_cost_usd": mean_cost,
        "baseline": baseline,
        "conditions": {
            "concurrency": declared["concurrency"],
            "model": payload["workspace"]["profile"]["model"],
            "temperature": payload["workspace"]["profile"]["temperature"],
            "top_p": payload["workspace"]["profile"]["top_p"],
            "frozen_evidence": payload["frozen_evidence"],
        },
    }
