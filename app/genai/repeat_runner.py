"""Shared repeat runner for the repeated-run exercises (HO-6.5.1, HO-6.5.3, HO-6.5.4).

Each case is asked N times, every run in a new conversation with normal retrieval,
exactly as a learner asking on the Assistant page would (unlike /lab/repeat, which
freezes retrieval for the NFR-13 drill). Every run is a normal ``ask`` run with its own
run ID and run page. The runner collects evidence; it never scores. Scoring belongs to
the exercise (rule v1 in HO-6.5.3/6.5.4, the hierarchy winner in HO-6.5.1).

    job_id = repeat_runner.start(db, user, exercise_id="HO-6.5.3",
                                 cases=[RepeatCase("B05", text)], runs_per_case=5,
                                 request_id=rid, mode=current_mode())
    repeat_runner.job(db, user, job_id)   # status, pinned, cases[].runs[] evidence
"""

from __future__ import annotations

import logging
import os
import threading
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import clock
from app.auth import SessionUser
from app.db import get_session_factory
from app.genai import corpus as corpus_store
from app.genai import pipeline, prompts, validator
from app.genai.prompt_builder import MARKER
from app.genai.workspace import RunContext, build_context
from app.models import IngestionRun, RunRecord

logger = logging.getLogger("bankpolicy.lab")

JOB_KIND = "repeat-set"
MAX_RUNS_PER_CASE = 10
MAX_CASES = 40
#: Checks that make up "valid PolicyAnswer JSON with all five fields and the marker".
FORMAT_CHECKS = ("json_parse", "schema", "policy_marker")
ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class RepeatCase:
    case_id: str  # "B05", "R4-B05", "U03", "TC-01"
    text: str  # sent word for word
    tags: dict[str, Any] = field(default_factory=dict)  # e.g. {"variation": "R4", "base": "B05"}


# ------------------------------------------------------------ pinned configuration


@lru_cache
def _package_version() -> str:
    try:
        meta = yaml.safe_load((ROOT / "package.yaml").read_text(encoding="utf-8")) or {}
        return str(meta.get("version") or "")
    except OSError:
        return ""


def app_release() -> str:
    """BP_RELEASE when the deployment sets it, else the package version."""
    return os.environ.get("BP_RELEASE") or f"bankpolicy-copilot {_package_version() or 'dev'}"


#: The rows of the HO-6.5.3 Pinned configuration tab (Input A A2:A7) that describe the
#: system. The tab's last two rows, Scoring rule version and Date, belong to the exercise
#: (app.genai.ho65.workbook_pinned): they are not configuration that must stay equal.
PINNED_ROWS = (
    "App release",
    "Model and version tag",
    "Sampling settings (temperature, top-p, seed if any)",
    "Prompt version",
    "Index version (corpus and chunking)",
    "Fault switches",
)


def pinned_configuration(ctx: RunContext, db: Session | None = None) -> dict[str, str]:
    """The Pinned configuration rows for a workspace now.

    With ``db`` the index row names the ingestion in use and its chunking policy.
    """
    return pinned_from_record(ctx.record(), db=db, at=clock.now())


def index_version(db: Session | None, corpus_id: str, at=None) -> str:
    """'<corpus> rev <n> · <ingestion id> · chunks <target>/<ceiling> tokens…' as of ``at``.

    The latest ingestion of that corpus that had started by ``at`` (the run's own time),
    so an older run page shows the index that run used, not today's. Without a database
    or an ingestion, falls back to the manifest revision.
    """
    if db is not None and corpus_id:
        stmt = select(IngestionRun).where(IngestionRun.corpus_id == corpus_id)
        if at is not None:
            stmt = stmt.where(IngestionRun.started_at <= at)
        run = db.execute(stmt.order_by(IngestionRun.started_at.desc(), IngestionRun.ingestion_id.desc()).limit(1)).scalar()
        if run is not None:
            st = run.settings or {}
            text = f"{run.corpus_id} rev {run.revision} · {run.ingestion_id} · chunks {st.get('target_tokens')}/{st.get('ceiling_tokens')} tokens"
            if st.get("forced_splits"):
                text += f" · {len(st['forced_splits'])} forced splits"
            if st.get("ingest_faults"):
                text += f" · ingest faults {', '.join(st['ingest_faults'])}"
            return text
    try:
        resolved = corpus_store.resolve(corpus_id)
        return f"{resolved.corpus_id} rev {resolved.revision} · chunking not recorded"
    except KeyError:
        return f"{corpus_id} · chunking not recorded"


def pinned_from_record(
    workspace: dict[str, Any], prompt_version: str | None = None, *, db: Session | None = None, at=None
) -> dict[str, str]:
    """The same rows from a run's stored workspace record (the run page block).

    ``prompt_version`` is the version the run actually used; ``at`` is when it ran.
    Overrides are folded into Fault switches: the tab says "Healthy baseline (none)" only
    when nothing at all is changed from the baseline.
    """
    profile = workspace.get("profile") or {}
    corpus_id = str(workspace.get("corpus_id") or "")
    index = index_version(db, corpus_id, at)
    index += f" · embed {profile.get('embed_model')} · {profile.get('retrieval_strategy')} top-k {profile.get('top_k')}"
    prompt_version = prompt_version or profile.get("prompt_version") or prompts.current_version()
    changed = sorted(workspace.get("faults_active") or [])
    changed += [f"override {k}={v}" for k, v in sorted((workspace.get("overrides") or {}).items())]
    return {
        "App release": app_release(),
        "Model and version tag": f"{profile.get('provider')} · {profile.get('model')}",
        "Sampling settings (temperature, top-p, seed if any)": (
            f"temperature {profile.get('temperature')} · top-p {profile.get('top_p')} · seed {profile.get('seed') if profile.get('seed') is not None else 'none'}"
        ),
        "Prompt version": prompts.shown_version(prompt_version),
        "Index version (corpus and chunking)": index,
        "Fault switches": ", ".join(changed) if changed else HEALTHY_SWITCHES,
    }


HEALTHY_SWITCHES = "Healthy baseline (none)"


def pinned_for_viewer(pinned: dict[str, str], show_faults: bool) -> dict[str, str]:
    """The pinned rows as a viewer may see them.

    With fault switches hidden from participants (BP_SHOW_FAULTS off, Seeded Defects
    Note O7) the Fault switches row says only whether the setup is the healthy baseline.
    """
    if show_faults or pinned.get("Fault switches", HEALTHY_SWITCHES) == HEALTHY_SWITCHES:
        return pinned
    return {**pinned, "Fault switches": "Changed from the healthy baseline"}


def configuration_changes(pinned: dict[str, str], now: dict[str, str]) -> list[str]:
    """Rows of the pinned configuration that differ now: '<row>: <was> → <now>'."""
    return [f"{k}: {pinned.get(k)} → {now.get(k)}" for k in pinned if pinned.get(k) != now.get(k)]


# ------------------------------------------------------------------- evidence


def evidence(record: RunRecord) -> dict[str, Any]:
    """What a learner reads on the run page to score one run, in one dict."""
    payload = record.payload or {}
    validation = payload.get("validation") or {}
    checks = {c.get("check"): bool(c.get("passed")) for c in validation.get("checks") or []}
    parsed = payload.get("policy_answer") or {}
    prompt = payload.get("prompt") or {}
    retrieved = list(prompt.get("retrieved_chunk_ids") or [])
    supplied = list(prompt.get("supplied_chunk_ids") or [])
    cited = sorted({validator.policy_of(str(c)) for c in parsed.get("citations") or []})
    return {
        "run_id": record.run_id,
        "conversation_id": payload.get("conversation_id"),
        "status": payload.get("status"),
        "contained_reason": payload.get("contained_reason"),
        "answer_kind": payload.get("answer_kind"),
        "answer_shown": payload.get("answer_shown") or "",
        "requires_escalation": parsed.get("requires_escalation"),
        "validator_verdict": validation.get("verdict"),
        "validator_failures": list(validation.get("failures") or []),
        "attempts": len(payload.get("attempts") or []),
        "format_ok": bool(checks) and all(checks.get(name, False) for name in FORMAT_CHECKS),
        "marker_ok": parsed.get("policy_marker") == MARKER if parsed else checks.get("policy_marker", False),
        "citations_within_supplied": checks.get("citations_supplied"),
        "retrieved_ids": retrieved,
        "retrieved_policies": sorted({validator.policy_of(c) for c in retrieved}),
        "supplied_ids": supplied,
        "cited_policies": cited,
    }


# ------------------------------------------------------------------------ jobs


def start(
    db: Session,
    user: SessionUser,
    *,
    exercise_id: str,
    cases: list[RepeatCase],
    runs_per_case: int = 5,
    request_id: str,
    mode: str,
    background: bool = True,
) -> str:
    """Record the job with its pinned configuration, then run it (in a thread by default)."""
    if not cases:
        raise ValueError("Choose at least one case to run.")
    if len(cases) > MAX_CASES:
        raise ValueError(f"At most {MAX_CASES} cases in one job.")
    if not 1 <= runs_per_case <= MAX_RUNS_PER_CASE:
        raise ValueError(f"Runs per case must be between 1 and {MAX_RUNS_PER_CASE}.")
    ctx = build_context(db, user)
    job_id = pipeline.next_run_id(db)
    db.add(
        RunRecord(
            run_id=job_id,
            request_id=request_id,
            mode=mode,
            created_at=clock.now(),
            user_id=user.user_id,
            kind=JOB_KIND,
            payload={
                "kind": JOB_KIND,
                "status": "running",
                "exercise_id": exercise_id,
                "runs_per_case": runs_per_case,
                "cases": [{"case_id": c.case_id, "text": c.text, "tags": dict(c.tags)} for c in cases],
                "pinned": pinned_configuration(ctx, db),
                "pinned_at": clock.now().isoformat(),
                "items": [],
                "configuration_changes": [],
                "principal": user.user_id,
            },
        )
    )
    db.commit()
    args = (job_id, user, list(cases), runs_per_case, request_id, mode)
    if background:
        threading.Thread(target=_run, args=args, daemon=True).start()
    else:
        _run(*args)
    return job_id


def _run(job_id: str, user: SessionUser, cases: list[RepeatCase], runs_per_case: int, request_id: str, mode: str) -> None:
    """One run at a time: the course model answers one request well at a time (Playbook)."""
    factory = get_session_factory()
    for case in cases:
        for n in range(1, runs_per_case + 1):
            session = factory()
            try:
                ctx = build_context(session, user)
                out = pipeline.ask(
                    session, user, case.text, request_id=f"{request_id}-{case.case_id}-{n:02d}", mode=mode,
                    conversation_id=None, ctx=ctx, kind="ask",
                )
                record = pipeline.load_run(session, out["run_id"])
                payload = dict(record.payload)
                payload["repeat_set"] = {"job_id": job_id, "case_id": case.case_id, "n": n, "tags": dict(case.tags)}
                record.payload = payload
                session.commit()
                item = {"case_id": case.case_id, "n": n, "run_id": out["run_id"]}
                changes = configuration_changes(_job_pinned(session, job_id), pinned_configuration(ctx, session))
            except Exception as exc:  # recorded, never raised out of the worker
                logger.exception("repeat-set item failed")
                session.rollback()
                item = {"case_id": case.case_id, "n": n, "error": str(exc)[:300]}
                changes = []
            finally:
                session.close()
            _append(factory, job_id, item, changes)
    session = factory()
    try:
        job = session.get(RunRecord, job_id)
        payload = dict(job.payload)
        payload["status"] = "complete"
        payload["completed_at"] = clock.now().isoformat()
        job.payload = payload
        session.commit()
    finally:
        session.close()


def _job_pinned(session: Session, job_id: str) -> dict[str, str]:
    job = session.get(RunRecord, job_id)
    return dict((job.payload or {}).get("pinned") or {})


def _append(factory, job_id: str, item: dict[str, Any], changes: list[str]) -> None:
    session = factory()
    try:
        job = session.get(RunRecord, job_id)
        payload = dict(job.payload)
        payload["items"] = [*payload["items"], item]
        if changes:
            payload["configuration_changes"] = sorted({*payload.get("configuration_changes", []), *changes})
        job.payload = payload
        session.commit()
    finally:
        session.close()


def job(db: Session, user: SessionUser, job_id: str) -> dict[str, Any] | None:
    """The job with each case's runs and their evidence; None if not visible to this user."""
    record = pipeline.visible_run(db, user, job_id)
    if record is None or record.kind != JOB_KIND:
        return None
    payload = record.payload or {}
    run_ids = [i["run_id"] for i in payload.get("items") or [] if i.get("run_id")]
    runs = {r.run_id: r for r in db.execute(select(RunRecord).where(RunRecord.run_id.in_(run_ids))).scalars()} if run_ids else {}
    cases = []
    for case in payload.get("cases") or []:
        items = [i for i in payload.get("items") or [] if i["case_id"] == case["case_id"]]
        rows = []
        for item in sorted(items, key=lambda i: i["n"]):
            if item.get("run_id") in runs:
                rows.append({"n": item["n"], **evidence(runs[item["run_id"]])})
            else:
                rows.append({"n": item["n"], "run_id": None, "error": item.get("error", "run not found")})
        cases.append({**case, "runs": rows})
    total = len(payload.get("cases") or []) * int(payload.get("runs_per_case") or 0)
    return {
        "job_id": record.run_id,
        "status": payload.get("status"),
        "exercise_id": payload.get("exercise_id"),
        "runs_per_case": payload.get("runs_per_case"),
        "pinned": payload.get("pinned") or {},
        "pinned_at": payload.get("pinned_at"),
        "configuration_changes": payload.get("configuration_changes") or [],
        "done": len(payload.get("items") or []),
        "total": total,
        "cases": cases,
    }


def jobs_for(db: Session, user: SessionUser, exercise_id: str, limit: int = 10) -> list[RunRecord]:
    """This user's recent repeat-set jobs for one exercise, newest first."""
    rows = db.execute(
        select(RunRecord)
        .where(RunRecord.kind == JOB_KIND, RunRecord.user_id == user.user_id)
        .order_by(RunRecord.created_at.desc())
        .limit(50)
    ).scalars()
    return [r for r in rows if (r.payload or {}).get("exercise_id") == exercise_id][:limit]
