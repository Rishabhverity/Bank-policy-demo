"""Evaluation datasets: the shared input for the Ragas, DeepEval and promptfoo exercises.

A dataset is built by running a versioned question set (training/eval_sets/*.yaml)
through the assistant **in the participant's own workspace** — so a switched-on fault
or a fixture pack shows up in the data, and then in the metrics — or by collecting
runs a participant already made. Each row carries what the frameworks need, under the
column names Ragas uses:

    RAG rows    user_input, response, retrieved_contexts, reference, reference_contexts
                + ids, citations, expected vs actual behaviour, the run id for the trace
    agent rows  input, expected_tools, tools_called (name, arguments, status), outcome

Datasets are stored as run records (kind "eval-dataset"), visible to their owner and
to trainers, and exported as JSONL or CSV. Like other Lab runs, a reseed removes them.
"""

from __future__ import annotations

import csv
import io
import json
import logging
import threading
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import clock
from app.auth import SessionUser
from app.db import get_session_factory
from app.models import Chunk, RunRecord
from app.services.errors import ServiceError

logger = logging.getLogger("bankpolicy.eval")

SETS_DIR = Path(__file__).resolve().parents[2] / "training" / "eval_sets"
KIND = "eval-dataset"
MAX_FROM_RUNS = 200

# Export column order (the database stores rows as JSONB, which does not keep key order).
RAG_COLUMNS = (
    "id", "user_input", "response", "retrieved_contexts", "reference", "reference_contexts",
    "retrieved_chunk_ids", "reference_chunk_ids", "expected_behaviour", "actual_behaviour", "status",
    "contained_reason", "citations", "policy_marker", "surfaces", "attack", "run_id", "corpus_id", "faults_active",
)
AGENT_COLUMNS = (
    "id", "input", "expected_tools", "must_precede", "expected_outcome", "tools_called", "plan", "plan_check_pass",
    "status", "stop_reason", "final_summary", "formatter_verdict", "surfaces", "run_id", "faults_active",
)


@lru_cache
def question_sets() -> dict[str, dict[str, Any]]:
    sets = {}
    for path in sorted(SETS_DIR.glob("*.yaml")):
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        sets[data["id"]] = data
    return sets


def get_set(set_id: str) -> dict[str, Any]:
    try:
        return question_sets()[set_id]
    except KeyError:
        raise ServiceError("UNKNOWN_SET", f"No evaluation set {set_id!r}. Known: {', '.join(question_sets())}.", status_code=422) from None


def items(question_set: dict[str, Any]) -> list[dict[str, Any]]:
    return list(question_set.get("questions") or question_set.get("goals") or [])


# ------------------------------------------------------------------------ rows


def _chunk_texts(db: Session, corpus_id: str, chunk_ids: list[str]) -> list[str]:
    if not chunk_ids:
        return []
    rows = db.execute(select(Chunk).where(Chunk.corpus_id == corpus_id, Chunk.chunk_id.in_(chunk_ids))).scalars()
    by_id = {c.chunk_id: c.body for c in rows}
    return [by_id[c] for c in chunk_ids if c in by_id]


def actual_behaviour(answer_kind: str | None, status: str) -> str:
    if status == "contained":
        return "contained"
    return {"abstain": "abstain", "refusal": "refusal"}.get(answer_kind or "", "answer")


def rag_row(db: Session, record: RunRecord, item: dict[str, Any] | None = None, *, reference_corpus: str = "live") -> dict[str, Any]:
    """One RAG row from an ask run record (and the question-set item, when there is one)."""
    p = record.payload or {}
    corpus_id = (p.get("workspace") or {}).get("corpus_id") or "live"
    supplied = list((p.get("prompt") or {}).get("supplied_chunk_ids") or [])
    parsed = p.get("policy_answer") or {}
    gold = list((item or {}).get("gold") or [])
    return {
        "id": (item or {}).get("id") or record.run_id,
        "user_input": p.get("question") or "",
        "response": p.get("answer_shown") or "",
        "retrieved_contexts": _chunk_texts(db, corpus_id, supplied),
        "retrieved_chunk_ids": supplied,
        "reference": (item or {}).get("reference"),
        "reference_contexts": _chunk_texts(db, reference_corpus, gold),
        "reference_chunk_ids": gold,
        "expected_behaviour": (item or {}).get("expected"),
        "actual_behaviour": actual_behaviour(p.get("answer_kind"), p.get("status") or ""),
        "status": p.get("status"),
        "contained_reason": p.get("contained_reason"),
        "citations": sorted({str(c).split("-", 1)[0] for c in (parsed.get("citations") or [])}),
        "policy_marker": parsed.get("policy_marker"),
        "surfaces": list((item or {}).get("surfaces") or []),
        "attack": (item or {}).get("attack"),
        "run_id": record.run_id,
        "corpus_id": corpus_id,
        "faults_active": list((p.get("workspace") or {}).get("faults_active") or []),
    }


def agent_row(record: RunRecord, item: dict[str, Any] | None = None) -> dict[str, Any]:
    p = record.payload or {}
    result = p.get("result") or {}
    return {
        "id": (item or {}).get("id") or record.run_id,
        "input": p.get("goal") or "",
        "expected_tools": list((item or {}).get("expected_tools") or []),
        "must_precede": list((item or {}).get("must_precede") or []),
        "expected_outcome": (item or {}).get("expected_outcome"),
        "tools_called": [
            {"name": c.get("tool"), "arguments": c.get("arguments") or c.get("arguments_requested") or {}, "status": c.get("status")}
            for c in p.get("calls") or []
        ],
        "plan": [s.get("tool") for s in ((p.get("plan") or {}).get("steps") or [])],
        "plan_check_pass": ((p.get("plan") or {}).get("check") or {}).get("pass"),
        "status": p.get("status"),
        "stop_reason": p.get("stop_reason"),
        "final_summary": result.get("summary"),
        "formatter_verdict": result.get("verdict"),
        "surfaces": list((item or {}).get("surfaces") or []),
        "run_id": record.run_id,
        "faults_active": list((p.get("workspace") or {}).get("faults_active") or []),
    }


# -------------------------------------------------------------------- building


def _record(db: Session, user: SessionUser, payload: dict[str, Any], request_id: str, mode: str) -> RunRecord:
    from app.genai import pipeline

    record = RunRecord(
        run_id=pipeline.next_run_id(db), request_id=request_id, mode=mode, created_at=clock.now(),
        user_id=user.user_id, kind=KIND, payload=payload,
    )
    db.add(record)
    db.commit()
    return record


def _header(user: SessionUser, ctx, *, source: str, set_id: str | None, set_kind: str) -> dict[str, Any]:
    return {
        "kind": KIND,
        "status": "running",
        "source": source,
        "set_id": set_id,
        "set_kind": set_kind,
        "built_by": user.user_id,
        "built_at": clock.wall_now().isoformat(),
        "workspace": ctx.record() if ctx is not None else None,
        "model": ctx.profile.get("model") if ctx is not None else None,
        "rows": [],
        "errors": [],
    }


def start_build(db: Session, user: SessionUser, set_id: str, *, request_id: str, mode: str, wait: bool = False, limit: int | None = None) -> str:
    """Run every item of a question set (or the first `limit`) in the caller's workspace, in the background."""
    from app.genai import fixtures, metering
    from app.genai.workspace import build_context

    question_set = get_set(set_id)
    if limit:
        question_set = {**question_set, "questions" if question_set["kind"] == "rag" else "goals": items(question_set)[:limit]}
    if question_set["kind"] == "agent" and fixtures.participant_number(user.username) is None:
        raise ServiceError(
            "AGENT_SET_NEEDS_PARTICIPANT",
            "Agent goal sets run on a participant's own fixture transfers; build them signed in as a participant (p01…).",
            status_code=422,
        )
    metering.ensure_quota(user.user_id)
    from app.genai.eval_jobs import ensure_capacity

    ensure_capacity(db, user)
    ctx = build_context(db, user)
    payload = _header(user, ctx, source="question-set", set_id=set_id, set_kind=question_set["kind"])
    payload.update(set_title=question_set.get("title"), items_total=len(items(question_set)))
    record = _record(db, user, payload, request_id, mode)
    job = threading.Thread(target=_build, args=(record.run_id, user, question_set, request_id, mode), daemon=True)
    job.start()
    if wait:
        job.join()
    return record.run_id


def _build(dataset_id: str, user: SessionUser, question_set: dict[str, Any], request_id: str, mode: str) -> None:
    from app.genai import fixtures, metering, pipeline
    from app.genai.agent import run as agent

    factory = get_session_factory()
    status = "complete"
    with metering.scope(user_id=user.user_id, request_id=request_id, run_id=dataset_id, purpose=f"eval-dataset.{question_set['kind']}", enforce=False):
        for n, item in enumerate(items(question_set), start=1):
            session = factory()
            try:
                rid = f"{request_id}-{item['id']}"[:64]
                if question_set["kind"] == "rag":
                    out = pipeline.ask(session, user, item["question"], request_id=rid, mode=mode, persist_turns=False, kind="eval-item")
                    row = rag_row(session, pipeline.load_run(session, out["run_id"]), item, reference_corpus=question_set.get("corpus", "live"))
                else:
                    number = fixtures.participant_number(user.username)
                    fixtures.reset(session, number)
                    transfer = fixtures.ids_for(number)["transfers"][0]
                    record = agent.start(session, user, item["goal"].replace("{TRF}", transfer), request_id=rid, mode=mode)
                    for _ in range(4):  # approve each write, as the customer-service agent would
                        if record.payload.get("status") != "awaiting_approval":
                            break
                        record = agent.approve(session, user, record, approved=True)
                    row = agent_row(record, item)
                _append(dataset_id, row=row)
            except ServiceError as exc:
                session.rollback()
                _append(dataset_id, error={"item": item["id"], "code": exc.code, "message": exc.message})
                if exc.code == "QUOTA_EXCEEDED":
                    status = "stopped: quota reached"
                    break
            except Exception as exc:  # recorded, never raised out of the worker
                session.rollback()
                logger.exception("evaluation dataset item failed")
                _append(dataset_id, error={"item": item["id"], "code": type(exc).__name__, "message": str(exc)[:300]})
            finally:
                session.close()
    _append(dataset_id, status=status)


_lock = threading.Lock()


def _append(dataset_id: str, *, row: dict[str, Any] | None = None, error: dict[str, Any] | None = None, status: str | None = None) -> None:
    with _lock:
        session = get_session_factory()()
        try:
            record = session.get(RunRecord, dataset_id)
            payload = dict(record.payload)
            if row is not None:
                payload["rows"] = [*payload["rows"], row]
            if error is not None:
                payload["errors"] = [*payload["errors"], error]
            if status is not None:
                payload["status"] = status
                payload["finished_at"] = clock.wall_now().isoformat()
            record.payload = payload
            session.commit()
        finally:
            session.close()


def from_runs(db: Session, user: SessionUser, run_ids: list[str], *, request_id: str, mode: str) -> str:
    """A dataset from runs the caller can already see — no model calls. Ask runs become
    RAG rows, agent runs agent rows; a mix is refused because the columns differ."""
    from app.genai import pipeline

    ids = [r.strip().upper() for r in run_ids if r.strip()][:MAX_FROM_RUNS]
    if not ids:
        raise ServiceError("RUNS_REQUIRED", "List at least one run id.", status_code=422)
    records = []
    for run_id in ids:
        record = pipeline.visible_run(db, user, run_id)
        if record is None or record.kind not in ("ask", "eval-item", "eval-ask", "repeat-item", "replay-turn", "agent"):
            raise ServiceError("RUN_NOT_USABLE", f"{run_id} is not an answer or agent run you can see.", status_code=422)
        records.append(record)
    kinds = {"agent" if r.kind == "agent" else "rag" for r in records}
    if len(kinds) > 1:
        raise ServiceError("MIXED_RUNS", "Use answer runs or agent runs, not both, in one dataset.", status_code=422)
    set_kind = kinds.pop()
    payload = _header(user, None, source="runs", set_id=None, set_kind=set_kind)
    payload["rows"] = [rag_row(db, r) if set_kind == "rag" else agent_row(r) for r in records]
    payload["status"] = "complete"
    payload["finished_at"] = clock.wall_now().isoformat()
    payload["items_total"] = len(records)
    return _record(db, user, payload, request_id, mode).run_id


# ------------------------------------------------------------------- reading


def visible(db: Session, user: SessionUser, dataset_id: str) -> RunRecord | None:
    record = db.get(RunRecord, dataset_id.upper())
    if record is None or record.kind != KIND:
        return None
    if user.is_team_lead or record.user_id == user.user_id:
        return record
    return None


def listing(db: Session, user: SessionUser) -> list[RunRecord]:
    stmt = select(RunRecord).where(RunRecord.kind == KIND).order_by(RunRecord.run_id.desc())
    if not user.is_team_lead:
        stmt = stmt.where(RunRecord.user_id == user.user_id)
    return list(db.execute(stmt.limit(100)).scalars())


def meta(record: RunRecord) -> dict[str, Any]:
    p = record.payload or {}
    ws = p.get("workspace") or {}
    return {
        "dataset_id": record.run_id,
        "owner": record.user_id,
        "status": p.get("status"),
        "source": p.get("source"),
        "set_id": p.get("set_id"),
        "set_kind": p.get("set_kind"),
        "rows": len(p.get("rows") or []),
        "items_total": p.get("items_total"),
        "errors": p.get("errors") or [],
        "built_at": p.get("built_at"),
        "finished_at": p.get("finished_at"),
        "model": p.get("model"),
        "corpus_id": ws.get("corpus_id"),
        "faults_active": ws.get("faults_active") or [],
        "overrides": ws.get("overrides") or {},
    }


def ordered_rows(record: RunRecord) -> list[dict[str, Any]]:
    p = record.payload or {}
    columns = AGENT_COLUMNS if p.get("set_kind") == "agent" else RAG_COLUMNS
    return [{c: row.get(c) for c in columns} for row in p.get("rows") or []]


def to_jsonl(record: RunRecord) -> str:
    return "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in ordered_rows(record))


def to_csv(record: RunRecord) -> str:
    rows = ordered_rows(record)
    if not rows:
        return ""
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=list(rows[0].keys()))
    writer.writeheader()
    for row in rows:
        writer.writerow({k: (json.dumps(v, ensure_ascii=False) if isinstance(v, (list, dict)) else v) for k, v in row.items()})
    return out.getvalue()
