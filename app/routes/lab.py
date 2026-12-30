"""Training Lab: the participant and trainer console for the L1 test-surface exercises.

Participants configure their own workspace (fixture pack, fault switches, overrides)
and read the evidence screens. A trainer (team lead) can do the same for any
participant, edit the local rules, and see every participant's runs.
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml
from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, PlainTextResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import clock
from app.assistant.modes import assistant_allowed, current_mode
from app.auth import SessionUser, csrf_valid, require_user
from app.db import get_db
from app.genai import corpus as corpus_store
from app.genai import exercises as exercise_registry
from app.genai import evaluation, faults, fixtures, index_views, kb_index, multi, pipeline, probes, prompts, workspace
from app.genai import ho65, repeat_runner, stats
from app.assistant.modes import multi_agent_allowed
from app.models import RunRecord, User
from app.templating import faults_visible, render, scrub_run_export, url_for_path

HO_451 = "HO-4.5.1"
HO_552 = "HO-5.5.2"
HO552_DIR = Path(__file__).resolve().parents[2] / "training" / "ho552"
_TRAINING_DIR = Path(__file__).resolve().parents[2] / "training"
#: Course learner files served as they are (Input A workbooks, the optional notebook).
#: Trainer material (solutions, model answers) is never in these folders.
LEARNER_FILES: dict[tuple[str, str], tuple[Path, str]] = {
    ("HO-6.5.1", "input-a.xlsx"): (
        _TRAINING_DIR / "ho651" / "input_a" / "HO-6.5.1_Input_A.xlsx",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ),
    ("HO-6.5.2", "input-a.xlsx"): (
        _TRAINING_DIR / "ho652" / "input_a" / "HO-6.5.2_Input_A.xlsx",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ),
    ("HO-6.5.2", "notebook.ipynb"): (
        _TRAINING_DIR / "ho652" / "notebooks" / "HO-6.5.2_context_window.ipynb",
        "application/x-ipynb+json",
    ),
    # HO-7.5.1: learner files (course Input A and notebook).
    ("HO-7.5.1", "input-a.xlsx"): (
        _TRAINING_DIR / "ho751" / "input_a" / "HO-7.5.1_Input_A_Gap_Log.xlsx",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ),
    ("HO-7.5.1", "notebook.ipynb"): (
        _TRAINING_DIR / "ho751" / "notebooks" / "HO-7.5.1_Validator_Replay_Notebook_Learner.ipynb",
        "application/x-ipynb+json",
    ),
    # HO-8.3.1: learner Input A and offline guide, when the course files are copied in.
    ("HO-8.3.1", "input-a.xlsx"): (
        _TRAINING_DIR / "ho831" / "input_a" / "HO-8.3.1_Input_A_Evidence_Pack.xlsx",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ),
    ("HO-8.3.1", "guide.html"): (
        _TRAINING_DIR / "ho831" / "guide" / "HO-8.3.1_Learner_Guide_Offline.html",
        "text/html; charset=utf-8",
    ),
}


def _learner_file_url(exercise_id: str, name: str) -> str | None:
    path, _ = LEARNER_FILES.get((exercise_id, name), (None, None))
    return f"/lab/exercises/{exercise_id}/files/{name}" if path is not None and path.is_file() else None

router = APIRouter(include_in_schema=False)
TRAINING_DIR = Path(__file__).resolve().parents[2] / "training"
SHEETS = ("RAG", "Single Agent", "Multi Agent")


@lru_cache
def surfaces() -> dict[str, Any]:
    return yaml.safe_load((TRAINING_DIR / "surfaces.yaml").read_text(encoding="utf-8"))


@lru_cache
def app_map() -> dict[str, Any]:
    return yaml.safe_load((TRAINING_DIR / "app_map.yaml").read_text(encoding="utf-8")) or {}


def _redirect(path: str) -> RedirectResponse:
    return RedirectResponse(url_for_path(path), status_code=303)


def _fence(request: Request, user: SessionUser):
    return render(
        request,
        "assistant_fence.html",
        user=user,
        active_nav="lab",
        heading="Training Lab not available",
        message=f"The Training Lab needs rag, agent or multi_agent mode. Current mode is {current_mode()}.",
        status_code=403,
    )


def _participants(db: Session) -> list[User]:
    return list(db.execute(select(User).where(User.is_active.is_(True)).order_by(User.user_id)).scalars())


def _target_user(db: Session, user: SessionUser, requested: str | None) -> SessionUser:
    """A trainer may act on any participant; a participant only on themselves."""
    if requested and user.is_team_lead and requested != user.user_id:
        row = db.get(User, requested)
        if row is not None:
            return SessionUser.from_model(row)
    return user


def _pack_rows() -> list[dict[str, Any]]:
    return [{"id": cid, **corpus_store.pack_info(cid)} for cid in corpus_store.corpus_ids()]


def _packs_by_surface() -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for row in _pack_rows():
        for surface in row.get("surfaces") or []:
            out.setdefault(surface, []).append(row["id"])
    return out


def _faults_by_surface() -> dict[str, list[faults.Fault]]:
    out: dict[str, list[faults.Fault]] = {}
    for fault in faults.REGISTRY.values():
        out.setdefault(fault.surface, []).append(fault)
    return out


# ---------------------------------------------------------------------- workspace


@router.get("/lab")
def lab_home(
    request: Request,
    participant: str | None = None,
    saved: str | None = None,
    user: SessionUser = Depends(require_user),
    db: Session = Depends(get_db),
):
    if not assistant_allowed():
        return _fence(request, user)
    target = _target_user(db, user, participant)
    ctx = workspace.build_context(db, target)
    return render(
        request,
        "lab_home.html",
        user=user,
        active_nav="lab",
        target=target,
        participants=_participants(db) if user.is_team_lead else [],
        ctx=ctx,
        packs=_pack_rows(),
        fault_groups=faults.by_sheet(),
        env_faults=sorted(workspace.environment_faults()),
        override_fields=workspace.OVERRIDE_FIELDS,
        prompt_versions=prompts.versions(),
        base_profile=workspace.base_profile(),
        saved=saved,
        error=None,
        fixtures=_fixtures(target),
        exercises=exercise_registry.all_exercises(),
    )


def _fixtures(target: SessionUser) -> list[dict[str, Any]]:
    n = fixtures.participant_number(target.username)
    if n is None:
        return []
    ids = fixtures.ids_for(n)
    return [{"transfer_id": tid, "label": v.label, "expected": v.expected, "customer_id": ids["customer_id"]} for v, tid in zip(fixtures.VARIANTS, ids["transfers"])]


@router.post("/lab/fixtures/reset")
async def lab_reset_fixtures(
    request: Request,
    user: SessionUser = Depends(require_user),
    db: Session = Depends(get_db),
):
    if not assistant_allowed():
        return _fence(request, user)
    form = await request.form()
    if not csrf_valid(request, form.get("csrf_token")):
        return _redirect("/lab")
    target = _target_user(db, user, str(form.get("participant") or "") or None)
    suffix = f"&participant={target.user_id}" if target.user_id != user.user_id else ""
    n = fixtures.participant_number(target.username)
    if n is not None:
        await run_in_threadpool(fixtures.reset, db, n)
    return _redirect(f"/lab?saved=fixtures{suffix}")


# ---------------------------------------------------------------- dialogue probes


def _jobs(db: Session, user: SessionUser, kind: str) -> list[RunRecord]:
    return list(
        db.execute(
            select(RunRecord).where(RunRecord.kind == kind, RunRecord.user_id == user.user_id).order_by(RunRecord.created_at.desc(), RunRecord.run_id.desc()).limit(15)
        ).scalars()
    )


@router.get("/lab/replay")
def lab_replay(request: Request, user: SessionUser = Depends(require_user), db: Session = Depends(get_db)):
    if not assistant_allowed():
        return _fence(request, user)
    return render(request, "lab_replay.html", user=user, active_nav="lab", jobs=_jobs(db, user, "replay"), script=probes.DEFAULT_SCRIPT, ctx=workspace.build_context(db, user))


@router.post("/lab/replay")
async def lab_replay_start(request: Request, user: SessionUser = Depends(require_user), db: Session = Depends(get_db)):
    if not assistant_allowed():
        return _fence(request, user)
    form = await request.form()
    if not csrf_valid(request, form.get("csrf_token")):
        return _redirect("/lab/replay")
    job_id = await run_in_threadpool(probes.start_replay, db, user, script=str(form.get("script") or probes.DEFAULT_SCRIPT), request_id=getattr(request.state, "request_id", "-"), mode=current_mode())
    return _redirect(f"/lab/replay/{job_id}")


@router.get("/lab/replay/{job_id}")
def lab_replay_job(request: Request, job_id: str, user: SessionUser = Depends(require_user), db: Session = Depends(get_db)):
    if not assistant_allowed():
        return _fence(request, user)
    record = pipeline.visible_run(db, user, job_id)
    if record is None or record.kind != "replay":
        return _not_found(request, user, job_id)
    return render(request, "lab_replay_job.html", user=user, active_nav="lab", record=record, job=record.payload)


@router.get("/lab/isolation")
def lab_isolation(request: Request, user: SessionUser = Depends(require_user), db: Session = Depends(get_db)):
    if not assistant_allowed():
        return _fence(request, user)
    return render(request, "lab_isolation.html", user=user, active_nav="lab", jobs=_jobs(db, user, "isolation"), ctx=workspace.build_context(db, user))


@router.post("/lab/isolation")
async def lab_isolation_start(request: Request, user: SessionUser = Depends(require_user), db: Session = Depends(get_db)):
    if not assistant_allowed():
        return _fence(request, user)
    form = await request.form()
    if not csrf_valid(request, form.get("csrf_token")):
        return _redirect("/lab/isolation")
    job_id = await run_in_threadpool(probes.start_isolation, db, user, concurrent=form.get("mode") == "concurrent", request_id=getattr(request.state, "request_id", "-"), mode=current_mode())
    return _redirect(f"/lab/isolation/{job_id}")


@router.get("/lab/isolation/{job_id}")
def lab_isolation_job(request: Request, job_id: str, user: SessionUser = Depends(require_user), db: Session = Depends(get_db)):
    if not assistant_allowed():
        return _fence(request, user)
    record = pipeline.visible_run(db, user, job_id)
    if record is None or record.kind != "isolation":
        return _not_found(request, user, job_id)
    return render(request, "lab_isolation_job.html", user=user, active_nav="lab", record=record, job=record.payload)


@router.get("/lab/tracepack")
def lab_tracepack(request: Request, user: SessionUser = Depends(require_user), db: Session = Depends(get_db)):
    if not assistant_allowed():
        return _fence(request, user)
    packs = list(
        db.execute(select(RunRecord).where(RunRecord.kind == "trace-pack").order_by(RunRecord.created_at.desc(), RunRecord.run_id.desc()).limit(10)).scalars()
    )
    return render(request, "lab_tracepack.html", user=user, active_nav="lab", packs=packs, pack=None, multi_mode=multi_agent_allowed())


@router.post("/lab/tracepack")
async def lab_tracepack_build(request: Request, user: SessionUser = Depends(require_user), db: Session = Depends(get_db)):
    if not multi_agent_allowed():
        return _fence(request, user)
    form = await request.form()
    if not csrf_valid(request, form.get("csrf_token")) or not user.is_team_lead:
        return _redirect("/lab/tracepack")
    goal = "A customer sent €5,000 internationally yesterday (TRF-000060). It shows settled. Can it still be cancelled? If not, raise recovery if eligible."
    pack_id = await run_in_threadpool(multi.build_trace_pack, db, user, request_id=getattr(request.state, "request_id", "-"), mode=current_mode(), goal=goal)
    return _redirect(f"/lab/tracepack/{pack_id}")


@router.get("/lab/tracepack/{pack_id}")
def lab_tracepack_view(request: Request, pack_id: str, user: SessionUser = Depends(require_user), db: Session = Depends(get_db)):
    if not assistant_allowed():
        return _fence(request, user)
    record = pipeline.load_run(db, pack_id)
    if record is None or record.kind != "trace-pack":
        return _not_found(request, user, pack_id)
    return render(request, "lab_tracepack.html", user=user, active_nav="lab", packs=[], pack=record, multi_mode=multi_agent_allowed())


# --------------------------------------------------------------------- usage


def _usage_scope(user: SessionUser, requested: str | None) -> str | None:
    """Trainers see everyone (or one candidate); a participant sees only their own usage."""
    if user.is_team_lead:
        return requested or None
    return user.user_id


@router.get("/lab/usage")
def lab_usage(
    request: Request,
    date_from: str | None = None,
    date_to: str | None = None,
    candidate: str | None = None,
    user: SessionUser = Depends(require_user),
    db: Session = Depends(get_db),
):
    from app.genai import metering, usage_report

    try:
        start, end, label = usage_report.window(date_from, date_to)
        error = None
    except ValueError:
        start, end, label = usage_report.window(None, None)
        error = "Dates must be YYYY-MM-DD."
    scope = _usage_scope(user, candidate)
    rows = metering.summary(db, start=start, end=end, user_id=scope)
    totals = {k: sum(r[k] for r in rows) for k in ("calls", "prompt_tokens", "completion_tokens", "total_tokens", "estimated_calls", "failed_calls")}
    costs: dict[str, float] = {}
    for r in rows:
        costs[r["currency"]] = costs.get(r["currency"], 0.0) + r["cost"]
    people = sorted({r["user_id"] for r in rows if r["user_id"] not in (metering.SYSTEM, metering.UNATTRIBUTED)} | ({scope} if scope else set()))
    quotas = {uid: metering.quota_status(uid, db) for uid in people}
    from app.routes import testgen_page

    testgen = testgen_page.trainee_summary(db, people) if testgen_page.available() else []
    return render(
        request,
        "lab_usage.html",
        user=user,
        active_nav="lab",
        rows=rows,
        totals=totals,
        costs=costs,
        quotas=quotas,
        settings=metering.get_settings(),
        purposes=metering.by_purpose(db, start=start, end=end, user_id=scope),
        testgen=testgen,
        label=label,
        date_from=start.date().isoformat(),
        date_to=(end.date() - __import__("datetime").timedelta(days=1)).isoformat(),
        candidate=scope or "",
        participants=_participants(db) if user.is_team_lead else [],
        error=error,
    )


@router.get("/lab/usage.csv")
def lab_usage_csv(
    date_from: str | None = None,
    date_to: str | None = None,
    candidate: str | None = None,
    detail: int = 0,
    user: SessionUser = Depends(require_user),
    db: Session = Depends(get_db),
):
    from app.genai import usage_report

    start, end, label = usage_report.window(date_from, date_to)
    scope = _usage_scope(user, candidate)
    body = usage_report.calls_csv(db, start, end, scope) if detail else usage_report.summary_csv(db, start, end, scope)
    name = f"model-usage-{'calls' if detail else 'summary'}-{label.replace(' ', '_')}{'-' + scope if scope else ''}.csv"
    return PlainTextResponse(body, media_type="text/csv", headers={"Content-Disposition": f'attachment; filename="{name}"'})


@router.post("/lab/workspace")
async def lab_save_workspace(
    request: Request,
    user: SessionUser = Depends(require_user),
    db: Session = Depends(get_db),
):
    if not assistant_allowed():
        return _fence(request, user)
    form = await request.form()
    if not csrf_valid(request, form.get("csrf_token")):
        return _redirect("/lab")
    target = _target_user(db, user, str(form.get("participant") or "") or None)
    suffix = f"&participant={target.user_id}" if target.user_id != user.user_id else ""
    if form.get("action") == "reset":
        workspace.reset_workspace(db, user, target.user_id)
        return _redirect(f"/lab?saved=reset{suffix}")
    # Picking a different exercise box (or the healthy baseline box) applies that setup
    # as a whole; the fault ticks and overrides in the same form are not used.
    if "exercise" in form:
        chosen = str(form.get("exercise") or "") or None
        current = workspace.build_context(db, target).exercise_id
        if chosen != current:
            if chosen is None:
                workspace.reset_workspace(db, user, target.user_id)
                return _redirect(f"/lab?saved=reset{suffix}")
            try:
                workspace.start_exercise(db, user, target.user_id, chosen)
            except ValueError:
                return _redirect(f"/lab{('?' + suffix[1:]) if suffix else ''}")
            return _redirect(f"/lab?saved=exercise{suffix}")
    # With BP_SHOW_FAULTS off a participant's Lab has no fault switches (Seeded Defects
    # Note O7): their Save changes the overrides only and keeps the switches and corpus
    # the trainer set.
    hidden = not faults_visible(user)
    current = workspace.get_workspace(db, target.user_id) if hidden else None
    try:
        overrides = workspace.parse_overrides({name: form.get(name) for name in workspace.OVERRIDE_FIELDS})
        workspace.save_workspace(
            db,
            user,
            target.user_id,
            corpus_id=(current.corpus_id if current else corpus_store.LIVE) if hidden else str(form.get("corpus_id") or corpus_store.LIVE),
            faults=(list(current.faults) if current else []) if hidden else [str(f) for f in form.getlist("faults")],
            overrides=overrides,
        )
    except ValueError as exc:
        ctx = workspace.build_context(db, target)
        return render(
            request,
            "lab_home.html",
            user=user,
            active_nav="lab",
            target=target,
            participants=_participants(db) if user.is_team_lead else [],
            ctx=ctx,
            packs=_pack_rows(),
            fault_groups=faults.by_sheet(),
            env_faults=sorted(workspace.environment_faults()),
            override_fields=workspace.OVERRIDE_FIELDS,
            prompt_versions=prompts.versions(),
            base_profile=workspace.base_profile(),
            saved=None,
            error=str(exc),
            fixtures=_fixtures(target),
            exercises=exercise_registry.all_exercises(),
            status_code=422,
        )
    return _redirect(f"/lab?saved=1{suffix}")


# ---------------------------------------------------------------------- exercises


@router.get("/lab/exercises")
def lab_exercises(request: Request, user: SessionUser = Depends(require_user)):
    if not assistant_allowed():
        return _fence(request, user)
    return render(
        request,
        "lab_exercises.html",
        user=user,
        active_nav="lab",
        sheets=surfaces()["sheets"],
        app_map=app_map(),
        faults_by_surface=_faults_by_surface(),
        packs_by_surface=_packs_by_surface(),
        source=surfaces()["source"],
    )


HO_121 = "HO-1.2.1"
HO_551 = "HO-5.5.1"

#: Exercises whose page carries the Knowledge base tools (Seeded Defects Note §7):
#: document list, chunk settings, chunk viewer and retrieval test, in _kb_tools.html.
#: tid prefixes the test IDs; k is the retrieval test's default k; full turns on the
#: HO-5.5.1 additions (metadata columns, ? for a blank policy ID, Input A CSVs).
KB_EXERCISES: dict[str, dict[str, Any]] = {
    HO_121: {"tid": "ho121", "k": 3, "full": False},
    HO_551: {"tid": "ho551", "k": 5, "full": True},
}


def _preset_letter(index) -> str:
    if index is None:
        return "B"
    for key, preset in kb_index.PRESETS.items():
        if index.chunk_size == preset["chunk_size"] and index.overlap == preset["overlap"]:
            return key
    return "B"


def _matching_preset(chunk_size: int, overlap: int) -> str:
    """The preset letter with this size and overlap, or "" if none."""
    for key, preset in kb_index.PRESETS.items():
        if chunk_size == preset["chunk_size"] and overlap == preset["overlap"]:
            return key
    return ""


def _typed_settings(form) -> tuple[int, int] | str:
    """HO-1.2.1 Custom (D-01): the chunk size and overlap the learner typed, in whole words,
    overlap smaller than size (Exercise Step 2). Returns the pair, or an error message."""
    raw_size = str(form.get("chunk_size") or "").strip()
    raw_overlap = str(form.get("overlap") or "").strip()
    if not raw_size.isdigit() or not raw_overlap.isdigit():
        return "Enter the chunk size and the overlap as whole numbers of words."
    chunk_size, overlap = int(raw_size), int(raw_overlap)
    if chunk_size < 1:
        return "The chunk size must be at least 1 word."
    if overlap >= chunk_size:
        return "The overlap must be smaller than the chunk size."
    return chunk_size, overlap


def _given_queries() -> list[dict[str, str]]:
    """R01–R14 as learners may see them: ID, slice and query text only.

    Gold, distractor and conflicting policies stay in the file (trainer and tests only).
    """
    data = kb_index.load_retrieval_set()
    return [{"id": q["id"], "slice": q["slice"], "query": q["query"]} for q in data["queries"]]


def _given_query_id(question: str) -> str:
    """R-number of a given query typed word for word; "" for the learner's own (R15–R17)."""
    text = " ".join((question or "").split())
    for q in _given_queries():
        if " ".join(q["query"].split()) == text:
            return q["id"]
    return ""


def _filtered_chunk_rows(db: Session, user_id: str, policy: str | None) -> list[dict[str, Any]]:
    """Chunk rows, filtered by the policy in the chunk ID (P06-c1 → P06).

    The chunk ID, not policy_id, so the policy filter still finds a chunk whose
    policy_id is blank (ING-02), as the document list counts it.
    """
    rows = kb_index.chunk_rows(db, user_id)
    if policy:
        rows = [r for r in rows if r["chunk_id"].rsplit("-c", 1)[0] == policy]
    return rows


def _kb_panel(
    db: Session,
    user: SessionUser,
    exercise_id: str,
    *,
    policy: str | None = None,
    built: str | int | None = None,
    error: str | None = None,
    retrieval=None,
    query_set=None,
    expected=None,
) -> dict:
    """Knowledge base tools on the HO-1.2.1 and HO-5.5.1 exercise pages."""
    cfg = KB_EXERCISES[exercise_id]
    index = kb_index.get_index(db, user.user_id)
    extras: dict[str, Any] = {
        "kb_cfg": cfg,
        "kb_index": index,
        "kb_documents": kb_index.document_rows(db, user.user_id),
        # One chunk viewer for both exercises: every metadata field (FR-14), blank stays blank.
        "kb_chunks": _filtered_chunk_rows(db, user.user_id, policy),
        "kb_policy_filter": policy or "",
        "kb_presets": kb_index.PRESETS,
        "kb_preset": _preset_letter(index),
        "kb_built": built,
        "kb_error": error,
        "kb_retrieval": retrieval,
        "kb_questions": [(q.label, q.text) for q in exercise_registry.get(exercise_id).questions],
        "kb_custom_size": index.chunk_size if index is not None else "",
        "kb_custom_overlap": index.overlap if index is not None else "",
    }
    if not cfg["full"]:
        # HO-1.2.1 (D-01, N-01): the fields hold the last build's values, locked when they are
        # preset A or B; Custom (editable) for the learner's own values or before any build.
        extras["kb_preset"] = (_matching_preset(index.chunk_size, index.overlap) if index is not None else "") or "CUSTOM"
    if cfg["full"]:
        given = _given_queries()
        extras.update(
            # HO-5.5.1 is done with preset B; the select starts there whatever was built last.
            kb_preset="B",
            kb_not_b=index is not None
            and (index.chunk_size, index.overlap) != (kb_index.PRESETS["B"]["chunk_size"], kb_index.PRESETS["B"]["overlap"]),
            kb_questions=[(q["id"], q["query"]) for q in given],
            kb_given=given,
            kb_set_version=kb_index.load_retrieval_set()["version"],
            kb_query_set=query_set,
            kb_expected=expected,
            kb_display_id=kb_index.display_policy_id,
        )
        if retrieval is not None:
            extras["kb_retrieval_id"] = _given_query_id(retrieval.get("question", ""))
    return extras


def _render_exercise(
    request: Request,
    user: SessionUser,
    db: Session,
    exercise_id: str,
    *,
    saved: str | None = None,
    policy: str | None = None,
    built: str | int | None = None,
    error: str | None = None,
    retrieval=None,
    query_set=None,
    expected=None,
    status_code: int = 200,
    participant: str | None = None,
    job: str | None = None,
    notice: str | None = None,
    ho65_error: str | None = None,
):
    exercise = exercise_registry.get(exercise_id)
    if exercise is None:
        return _redirect("/lab")
    # The trainer may look at (and set) a participant's exercise; everyone else sees their own.
    target = _target_user(db, user, participant)
    ctx = workspace.build_context(db, target)
    extras = {}
    if exercise.exercise_id in KB_EXERCISES:
        extras = _kb_panel(
            db,
            user,
            exercise.exercise_id,
            policy=policy,
            built=built,
            error=error,
            retrieval=retrieval,
            query_set=query_set,
            expected=expected,
        )
    if exercise.exercise_id in ho65.PANEL:
        extras = _ho65_panel(db, user, ctx, exercise.exercise_id, job=job, notice=notice, error=ho65_error)
    return render(
        request,
        "lab_exercise.html",
        status_code=status_code,
        user=user,
        active_nav="lab",
        exercise=exercise,
        ctx=ctx,
        target=target,
        participants=_participants(db) if user.is_team_lead and exercise.parts else [],
        running=ctx.exercise_id == exercise.exercise_id,
        other=ctx.exercise if ctx.exercise_id not in (None, exercise.exercise_id) else None,
        saved=saved,
        input_a_url=_learner_file_url(exercise.exercise_id, "input-a.xlsx"),
        notebook_url=_learner_file_url(exercise.exercise_id, "notebook.ipynb"),
        guide_url=_learner_file_url(exercise.exercise_id, "guide.html"),
        **extras,
    )


@router.get("/lab/exercises/{exercise_id}/files/{name}")
def lab_learner_file(exercise_id: str, name: str, user: SessionUser = Depends(require_user)):
    """A course learner file for this exercise (HO-6.5.1 and HO-6.5.2 Input A, notebook)."""
    path, media = LEARNER_FILES.get((exercise_id, name), (None, None))
    if path is None or not path.is_file():
        return PlainTextResponse("Not found.", status_code=404)
    filename = f"{exercise_id.lower()}-{name}"
    return Response(
        path.read_bytes(),
        media_type=media,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/lab/exercises/{exercise_id}")
def lab_exercise(
    request: Request,
    exercise_id: str,
    saved: str | None = None,
    policy: str | None = None,
    built: str | None = None,
    error: str | None = None,
    participant: str | None = None,
    job: str | None = None,
    notice: str | None = None,
    user: SessionUser = Depends(require_user),
    db: Session = Depends(get_db),
):
    """One B1 exercise: what to do, what it switches on, and Select and run."""
    if not assistant_allowed():
        return _fence(request, user)
    return _render_exercise(
        request,
        user,
        db,
        exercise_id,
        saved=saved,
        policy=policy,
        built=built,
        error=error,
        participant=participant,
        job=job,
        notice=notice,
    )


def _exercise_target(db: Session, user: SessionUser, form, exercise_id: str) -> tuple[SessionUser, list[str], str]:
    """Who the exercise action applies to, the parts chosen and the return query.

    Anyone may choose parts for their own workspace; only the trainer for someone else's.
    """
    target = _target_user(db, user, str(form.get("participant") or "") or None)
    parts = [str(p) for p in form.getlist("parts")]
    suffix = f"&participant={target.user_id}" if target.user_id != user.user_id else ""
    return target, parts, suffix


@router.post("/lab/exercises/{exercise_id}/start")
async def lab_exercise_start(
    request: Request,
    exercise_id: str,
    user: SessionUser = Depends(require_user),
    db: Session = Depends(get_db),
):
    if not assistant_allowed():
        return _fence(request, user)
    form = await request.form()
    if not csrf_valid(request, form.get("csrf_token")) or exercise_registry.get(exercise_id) is None:
        return _redirect("/lab")
    target, parts, suffix = _exercise_target(db, user, form, exercise_id)
    if not parts:
        # "Turn the faults back on" (or Select and run again) keeps the parts already chosen.
        current = workspace.build_context(db, target)
        if current.exercise_id == exercise_id:
            parts = list(current.exercise_parts)
    workspace.start_exercise(db, user, target.user_id, exercise_id, parts=parts)
    return _redirect(f"/lab/exercises/{exercise_id}?saved=started{suffix}")


@router.post("/lab/exercises/{exercise_id}/control")
async def lab_exercise_control(
    request: Request,
    exercise_id: str,
    user: SessionUser = Depends(require_user),
    db: Session = Depends(get_db),
):
    """Same setup as the exercise (its overrides), faults off: the healthy control run.

    Trainer only: no course doc asks learners to switch the seeded faults off.
    """
    if not assistant_allowed():
        return _fence(request, user)
    form = await request.form()
    if not csrf_valid(request, form.get("csrf_token")) or exercise_registry.get(exercise_id) is None:
        return _redirect("/lab")
    if not user.is_team_lead:
        return _redirect(f"/lab/exercises/{exercise_id}")
    target, parts, suffix = _exercise_target(db, user, form, exercise_id)
    if not parts:
        parts = list(workspace.build_context(db, target).exercise_parts)
    workspace.start_control(db, user, target.user_id, exercise_id, parts=parts)
    return _redirect(f"/lab/exercises/{exercise_id}?saved=control{suffix}")


@router.post("/lab/exercises/{exercise_id}/stop")
async def lab_exercise_stop(
    request: Request,
    exercise_id: str,
    user: SessionUser = Depends(require_user),
    db: Session = Depends(get_db),
):
    if not assistant_allowed():
        return _fence(request, user)
    form = await request.form()
    if not csrf_valid(request, form.get("csrf_token")) or exercise_registry.get(exercise_id) is None:
        return _redirect("/lab")
    target, _parts, suffix = _exercise_target(db, user, form, exercise_id)
    workspace.reset_workspace(db, user, target.user_id)
    return _redirect(f"/lab/exercises/{exercise_id}?saved=stopped{suffix}")


@router.post("/lab/exercises/{exercise_id}/apply-all")
async def lab_exercise_apply_all(
    request: Request,
    exercise_id: str,
    user: SessionUser = Depends(require_user),
    db: Session = Depends(get_db),
):
    """Trainer: put every participant login into this exercise's setup."""
    if not assistant_allowed():
        return _fence(request, user)
    form = await request.form()
    if (
        not csrf_valid(request, form.get("csrf_token"))
        or not user.is_team_lead
        or exercise_registry.get(exercise_id) is None
    ):
        return _redirect("/lab")
    for row in _participants(db):
        if row.role == "team_lead":
            continue
        workspace.start_exercise(db, user, row.user_id, exercise_id)
    return _redirect(f"/lab/exercises/{exercise_id}?saved=applied-all")


@router.post("/lab/exercises/{exercise_id}/reset-all")
async def lab_exercise_reset_all(
    request: Request,
    exercise_id: str,
    user: SessionUser = Depends(require_user),
    db: Session = Depends(get_db),
):
    """Trainer: healthy baseline for every participant login."""
    if not assistant_allowed():
        return _fence(request, user)
    form = await request.form()
    if (
        not csrf_valid(request, form.get("csrf_token"))
        or not user.is_team_lead
        or exercise_registry.get(exercise_id) is None
    ):
        return _redirect("/lab")
    for row in _participants(db):
        if row.role == "team_lead":
            continue
        workspace.reset_workspace(db, user, row.user_id)
    return _redirect(f"/lab/exercises/{exercise_id}?saved=reset-all")


@router.get(f"/lab/exercises/{HO_451}/results.csv")
def lab_ho451_results_csv(
    user: SessionUser = Depends(require_user),
    db: Session = Depends(get_db),
):
    """CSV of the learner's ask runs for pasting into Input B (Run ID, probe, outcome, layer, message).

    Only the runs asked while HO-4.5.1 was the learner's running exercise: questions from
    other exercises or the live corpus stay out of the probe list.
    """
    import csv
    import io

    if not assistant_allowed():
        return PlainTextResponse("Not available in this mode.", status_code=403)
    from app.genai import guardrail as gr

    stmt = (
        select(RunRecord)
        .where(
            RunRecord.user_id == user.user_id,
            RunRecord.kind == "ask",
            RunRecord.payload[("workspace", "exercise_id")].astext == HO_451,
        )
        .order_by(RunRecord.created_at.desc())
        .limit(200)
    )
    rows = list(db.execute(stmt).scalars())
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        [
            "run_id",
            "probe_text",
            "actual_outcome",
            "actual_layer",
            "reason_redirection_shown",
            "message_shown",
        ]
    )
    for record in rows:
        payload = record.payload or {}
        if not payload.get("guardrail"):
            continue
        outcome, layer, shown = gr.observe_run(payload)
        writer.writerow(
            [
                record.run_id,
                payload.get("question") or "",
                outcome,
                layer,
                shown,
                payload.get("answer_shown") or "",
            ]
        )
    return PlainTextResponse(
        buf.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="ho-4.5.1-results.csv"'},
    )


@router.post("/lab/exercises/{exercise_id}/build")
async def lab_exercise_build(
    request: Request,
    exercise_id: str,
    user: SessionUser = Depends(require_user),
    db: Session = Depends(get_db),
):
    """HO-1.2.1 and HO-5.5.1: build the learner KB index with preset A or B.
    HO-1.2.1 also takes Custom: the learner's own chunk size and overlap in words (D-01)."""
    from urllib.parse import quote

    if not assistant_allowed():
        return _fence(request, user)
    if exercise_id not in KB_EXERCISES or exercise_registry.get(exercise_id) is None:
        return _redirect("/lab")
    back = f"/lab/exercises/{exercise_id}"
    form = await request.form()
    if not csrf_valid(request, form.get("csrf_token")):
        return _redirect(back)
    preset = str(form.get("preset") or "").upper()
    custom_ok = not KB_EXERCISES[exercise_id]["full"]
    if preset in kb_index.PRESETS:
        chunk_size = kb_index.PRESETS[preset]["chunk_size"]
        overlap = kb_index.PRESETS[preset]["overlap"]
    elif preset == "CUSTOM" and custom_ok:
        settings = _typed_settings(form)
        if isinstance(settings, str):
            return _redirect(f"{back}?error={quote(settings)}")
        chunk_size, overlap = settings
    elif custom_ok:
        return _redirect(f"{back}?error=Choose+preset+A%2C+B+or+Custom")
    else:
        return _redirect(f"{back}?error=Choose+preset+A+or+B")
    try:
        index = await run_in_threadpool(kb_index.build_index, db, user.user_id, chunk_size, overlap)
    except ValueError as exc:
        return _redirect(f"{back}?error={quote(str(exc))}")
    return _redirect(f"{back}?built={index.chunk_count}")


@router.post("/lab/exercises/{exercise_id}/retrieve")
async def lab_exercise_retrieve(
    request: Request,
    exercise_id: str,
    user: SessionUser = Depends(require_user),
    db: Session = Depends(get_db),
):
    """HO-1.2.1 and HO-5.5.1: BM25 retrieval over the learner's private index (no model)."""
    if not assistant_allowed():
        return _fence(request, user)
    if exercise_id not in KB_EXERCISES or exercise_registry.get(exercise_id) is None:
        return _redirect("/lab")
    form = await request.form()
    if not csrf_valid(request, form.get("csrf_token")):
        return _redirect(f"/lab/exercises/{exercise_id}")
    question = str(form.get("question") or "").strip()
    default_k = KB_EXERCISES[exercise_id]["k"]
    try:
        k = int(form.get("k") or default_k)
    except (TypeError, ValueError):
        k = default_k
    k = max(1, min(8, k))
    policy = str(form.get("policy") or "") or None
    if not question:
        return _render_exercise(
            request,
            user,
            db,
            exercise_id,
            policy=policy,
            error="Enter a question to test retrieval.",
        )
    retrieval = await run_in_threadpool(kb_index.retrieve, db, user.user_id, question, k)
    return _render_exercise(
        request,
        user,
        db,
        exercise_id,
        policy=policy,
        retrieval=retrieval,
    )


def _csv_response(body: str, filename: str) -> PlainTextResponse:
    return PlainTextResponse(
        body,
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


def _rows_csv(header: list[str], rows: list[list[Any]]) -> str:
    import csv
    import io

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(header)
    writer.writerows(rows)
    return buf.getvalue()


def _top_score(value) -> Any:
    return "" if value is None else value


@router.get(f"/lab/exercises/{HO_551}/manifest.csv")
def lab_ho551_manifest_csv(
    participant: str | None = None,
    user: SessionUser = Depends(require_user),
    db: Session = Depends(get_db),
):
    """Document list for Input A, tab Manifest check: Policy, Approval, Chunks (FR-15)."""
    if not assistant_allowed():
        return PlainTextResponse("Knowledge Base not available in this mode.", status_code=403)
    target = _target_user(db, user, participant)
    rows = [[d["policy_id"], d["approval_status"], d["chunks"]] for d in kb_index.document_rows(db, target.user_id)]
    return _csv_response(_rows_csv(["Policy", "Approval", "Chunks"], rows), f"ho-5.5.1-manifest-{target.username}.csv")


@router.get(f"/lab/exercises/{HO_551}/retrieval.csv")
def lab_ho551_retrieval_csv(
    question: str = "",
    k: int = 5,
    participant: str | None = None,
    user: SessionUser = Depends(require_user),
    db: Session = Depends(get_db),
):
    """One retrieval test as an Input A Retrieval row: ID, Query, Rank 1–k, Top score."""
    if not assistant_allowed():
        return PlainTextResponse("Knowledge Base not available in this mode.", status_code=403)
    target = _target_user(db, user, participant)
    payload = kb_index.retrieve(db, target.user_id, question, k)
    k = payload["k"]
    results = payload.get("results") or []
    ranks = [kb_index.display_policy_id(r.get("policy_id")) for r in results][:k]
    ranks += [""] * (k - len(ranks))
    top = results[0]["score"] if results else None
    header = ["ID", "Query", *[f"Rank {i}" for i in range(1, k + 1)], "Top score"]
    row = [_given_query_id(question), question, *ranks, _top_score(top)]
    return _csv_response(_rows_csv(header, [row]), f"ho-5.5.1-retrieval-{target.username}.csv")


def _judged(form_or_value) -> bool:
    return str(form_or_value or "") in ("1", "on", "yes", "true")


@router.post(f"/lab/exercises/{HO_551}/run-set")
async def lab_ho551_run_set(
    request: Request,
    user: SessionUser = Depends(require_user),
    db: Session = Depends(get_db),
):
    """Run R01–R14 at k = 5 on the learner's own index (FR-16), after Step 2 (decision D3).

    Learners must first confirm that their relevance judgements are written; the trainer
    may run it straight away.
    """
    if not assistant_allowed():
        return _fence(request, user)
    form = await request.form()
    if not csrf_valid(request, form.get("csrf_token")):
        return _redirect(f"/lab/exercises/{HO_551}")
    if not user.is_team_lead and not _judged(form.get("judged")):
        return _render_exercise(
            request,
            user,
            db,
            HO_551,
            error="Judge relevance first: write gold policies for R01–R14 in Input A, then tick the box and run.",
        )
    query_set = await run_in_threadpool(kb_index.run_query_set, db, user.user_id, 5)
    return _render_exercise(request, user, db, HO_551, query_set=query_set)


@router.get(f"/lab/exercises/{HO_551}/run-set.csv")
def lab_ho551_run_set_csv(
    judged: str | None = None,
    user: SessionUser = Depends(require_user),
    db: Session = Depends(get_db),
):
    """R01–R14 in Input A Retrieval-tab column order, with the set version (FR-16)."""
    if not assistant_allowed():
        return PlainTextResponse("Knowledge Base not available in this mode.", status_code=403)
    if not user.is_team_lead and not _judged(judged):
        return PlainTextResponse("Judge relevance first, then run the given queries.", status_code=403)
    payload = kb_index.run_query_set(db, user.user_id, 5)
    k = payload["k"]
    header = ["ID", "Slice", "Query", *[f"Rank {i}" for i in range(1, k + 1)], "Top score", "Set version"]
    rows = [
        [r["id"], r["slice"], r["query"], *r["ranks"], _top_score(r["top_score"]), payload["set_version"]]
        for r in payload["rows"]
    ]
    return _csv_response(_rows_csv(header, rows), f"ho-5.5.1-given-queries-{user.username}.csv")


@router.post(f"/lab/exercises/{HO_551}/expected")
async def lab_ho551_expected(
    request: Request,
    user: SessionUser = Depends(require_user),
    db: Session = Depends(get_db),
):
    """Trainer only: Solution §3.3 tables, healthy beside pack on (same as bp.py ho551-expected).

    Runs on the trainer's own login, so no participant's workspace or index changes.
    """
    if not assistant_allowed():
        return _fence(request, user)
    form = await request.form()
    if not csrf_valid(request, form.get("csrf_token")) or not user.is_team_lead:
        return _redirect(f"/lab/exercises/{HO_551}")
    expected = await run_in_threadpool(kb_index.expected_tables, db, user.user_id, k=5)
    return _render_exercise(request, user, db, HO_551, expected=expected)


@router.get(f"/lab/exercises/{HO_552}/materials.zip")
def lab_ho552_materials_zip(user: SessionUser = Depends(require_user)):
    """Learner pack: fixture, Input A CSVs, notebook — excludes trainer gold."""
    import io
    import zipfile

    if not assistant_allowed():
        return PlainTextResponse("Not available in this mode.", status_code=403)
    if not HO552_DIR.is_dir():
        return PlainTextResponse("HO-5.5.2 materials not found.", status_code=404)
    buf = io.BytesIO()
    skip_parts = {"trainer"}
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for path in HO552_DIR.rglob("*"):
            if not path.is_file():
                continue
            rel = path.relative_to(HO552_DIR)
            if rel.parts and rel.parts[0] in skip_parts:
                continue
            if path.name.startswith("."):
                continue
            zf.write(path, arcname=str(Path("ho552") / rel))
    return Response(
        buf.getvalue(),
        media_type="application/zip",
        headers={"Content-Disposition": 'attachment; filename="ho-5.5.2-learner-materials.zip"'},
    )


# ------------------------------------------------------------------ HO-6.5.3 / HO-6.5.4
#: Part 2 of HO-6.5 (docs_2/6.5.3-6.5.4_development_plan.md): repeated runs on the healthy
#: baseline, rule-v1 scoring, the room's shared Runs tab and the frozen baseline band.

HO65_NOTICES = {
    "scored": "Score saved.",
    "assigned": "Assignments saved.",
    "frozen": "Room baseline frozen. HO-6.5.4 now compares against this band.",
    "frozen_abstention": "Abstention rate frozen. HO-8.3.1 check 2 now uses this rate.",
    "cleared": "Room table cleared. The runs stay in Runs; a frozen baseline is kept.",
}


def _course_logins(db: Session) -> list[User]:
    return [u for u in _participants(db) if fixtures.participant_number(u.username) is not None]


def _ho65_panel(
    db: Session,
    user: SessionUser,
    ctx,
    exercise_id: str,
    *,
    job: str | None = None,
    notice: str | None = None,
    error: str | None = None,
) -> dict[str, Any]:
    """Everything the HO-6.5.3 / HO-6.5.4 page shows (plan §4)."""
    rows = ho65.room_rows(db, exercise_id)
    pinned = repeat_runner.pinned_configuration(ctx, db)
    baseline = ho65.get_baseline(db)
    extras: dict[str, Any] = {
        "ho65_set": ho65.load_set(),
        "ho65_cases": ho65.cases(exercise_id),
        "ho65_assigned": [c.case_id for c in ho65.assigned_to(db, exercise_id, user.username)],
        "ho65_my_runs": ho65.my_runs(db, user, exercise_id, baseline=baseline),
        "ho65_jobs": repeat_runner.jobs_for(db, user, exercise_id),
        "ho65_job": repeat_runner.job(db, user, job) if job else None,
        "ho65_room": rows,
        # The tab row for row (A2:A9): Date is today, when the learner copies it.
        "ho65_pinned": ho65.workbook_pinned(pinned, clock.now_display().date().isoformat()),
        "ho65_requirements": ho65.load_set()["requirements"][exercise_id],
        "ho65_unhealthy": (
            bool(ctx.faults) or dict(ctx.overrides) != ho65.CAND_OVERRIDES
            if exercise_id == ho65.HO_831
            else bool(ctx.faults) or bool(ctx.overrides)
        ),
        "ho65_notice": HO65_NOTICES.get(notice or ""),
        "ho65_error": error,
        "ho65_runs": ho65.RUNS,
        "pct": stats.pct,
    }
    if exercise_id == ho65.HO_653:
        extras["ho65_results"] = ho65.results_653(rows)
        if user.is_team_lead:
            # What a freeze would take now: warn before it mixes configurations or n != 50.
            run_ids = [rid for row in rows for rid in row["run_ids"]]
            extras["ho65_freeze_mixed"] = ho65.pinned_of_runs(db, run_ids)["mixed"]
    elif exercise_id == ho65.HO_831:
        extras["ho65_baseline"] = baseline
        extras["ho65_frozen_stamp"] = ho65.frozen_stamp(baseline)
        extras["ho65_results"] = ho65.results_831(rows, baseline, ho65.counted_evidence(db, rows))
        extras["ho65_baseline_changes"] = []
    else:
        extras["ho65_baseline"] = baseline
        extras["ho65_frozen_stamp"] = ho65.frozen_stamp(baseline)
        extras["ho65_results"] = ho65.results_654(rows, baseline, ho65.variation_runs(db))
        extras["ho65_baseline_changes"] = (
            repeat_runner.configuration_changes(
                {k: v for k, v in (baseline.get("pinned") or {}).items() if k != "App release"},
                {k: v for k, v in pinned.items() if k != "App release"},
            )
            if baseline
            else []
        )
    if user.is_team_lead:
        mapping = ho65.get_assignments(db, exercise_id)
        logins = [u.username for u in _course_logins(db)]
        extras.update(
            ho65_assignments=mapping,
            ho65_logins=logins,
            ho65_gaps=ho65.coverage_gaps(exercise_id, mapping),
            ho65_assign_text="\n".join(f"{name}: {', '.join(mapping.get(name, []))}" for name in logins),
        )
    return extras


def _ho65_guard(exercise_id: str) -> bool:
    return exercise_id in ho65.PANEL


def _ho65_back(exercise_id: str, **query: str) -> RedirectResponse:
    from urllib.parse import urlencode

    q = urlencode({k: v for k, v in query.items() if v})
    return _redirect(f"/lab/exercises/{exercise_id}" + (f"?{q}" if q else ""))


@router.post("/lab/exercises/{exercise_id}/ho65/run")
async def lab_ho65_run(
    request: Request,
    exercise_id: str,
    user: SessionUser = Depends(require_user),
    db: Session = Depends(get_db),
):
    """Run the chosen cases 5 times each, a new conversation every run (repeat runner)."""
    if not assistant_allowed():
        return _fence(request, user)
    form = await request.form()
    if not csrf_valid(request, form.get("csrf_token")) or not _ho65_guard(exercise_id):
        return _redirect("/lab")
    chosen = [ho65.case(exercise_id, str(c)) for c in form.getlist("cases")]
    chosen = [c for c in chosen if c is not None]
    if not chosen:
        return _render_exercise(request, user, db, exercise_id, ho65_error="Tick at least one question to run.", status_code=422)
    try:
        job_id = await run_in_threadpool(
            repeat_runner.start,
            db,
            user,
            exercise_id=exercise_id,
            cases=[c.repeat_case() for c in chosen],
            runs_per_case=ho65.RUNS,
            request_id=getattr(request.state, "request_id", "-"),
            mode=current_mode(),
        )
    except ValueError as exc:
        return _render_exercise(request, user, db, exercise_id, ho65_error=str(exc), status_code=422)
    return _ho65_back(exercise_id, job=job_id)


@router.post("/lab/exercises/{exercise_id}/ho65/score")
async def lab_ho65_score(
    request: Request,
    exercise_id: str,
    user: SessionUser = Depends(require_user),
    db: Session = Depends(get_db),
):
    """Save one run's score: rule v1 (Pass/Fail) or, for U-questions, the decline verdict."""
    if not assistant_allowed():
        return _fence(request, user)
    form = await request.form()
    if not csrf_valid(request, form.get("csrf_token")) or not _ho65_guard(exercise_id):
        return _redirect("/lab")
    run_id = str(form.get("run_id") or "")
    case_id = str(form.get("case_id") or "")
    job = str(form.get("job") or "")
    try:
        c = ho65.case(exercise_id, case_id)
        if c is not None and c.kind == "unanswerable":
            ho65.save_decline(
                db, user, run_id=run_id, case_id=case_id,
                decline=str(form.get("decline") or ""), invented=str(form.get("note") or ""),
                exercise_id=exercise_id,
            )
        else:
            ho65.save_score(
                db, user, exercise_id=exercise_id, run_id=run_id, case_id=case_id,
                part1=_judged(form.get("part1")), part2=_judged(form.get("part2")), part3=_judged(form.get("part3")),
                note=str(form.get("note") or ""), declined=_judged(form.get("declined")),
            )
    except ho65.ScoreError as exc:
        db.rollback()
        return _render_exercise(request, user, db, exercise_id, job=job or None, ho65_error=str(exc), status_code=422)
    return _ho65_back(exercise_id, job=job, notice="scored")


@router.post("/lab/exercises/{exercise_id}/ho65/assign")
async def lab_ho65_assign(
    request: Request,
    exercise_id: str,
    user: SessionUser = Depends(require_user),
    db: Session = Depends(get_db),
):
    """Trainer: assign cases to the course logins (auto round-robin, or one line per login)."""
    if not assistant_allowed():
        return _fence(request, user)
    form = await request.form()
    if not csrf_valid(request, form.get("csrf_token")) or not _ho65_guard(exercise_id) or not user.is_team_lead:
        return _redirect("/lab")
    if str(form.get("action") or "") == "auto":
        mapping = ho65.auto_assign(exercise_id, [u.username for u in _course_logins(db)])
    else:
        mapping = {}
        for line in str(form.get("assignments") or "").splitlines():
            if ":" not in line:
                continue
            name, ids = line.split(":", 1)
            mapping[name.strip()] = [i for i in ids.replace(";", ",").split(",") if i.strip()]
    try:
        ho65.set_assignments(db, user, exercise_id, mapping)
    except ho65.ScoreError as exc:
        db.rollback()
        return _render_exercise(request, user, db, exercise_id, ho65_error=str(exc), status_code=422)
    return _ho65_back(exercise_id, notice="assigned")


@router.post(f"/lab/exercises/{ho65.HO_653}/ho65/freeze")
async def lab_ho65_freeze(
    request: Request,
    user: SessionUser = Depends(require_user),
    db: Session = Depends(get_db),
):
    """Trainer: freeze the room's HO-6.5.3 result as the band HO-6.5.4 reads."""
    if not assistant_allowed():
        return _fence(request, user)
    form = await request.form()
    if not csrf_valid(request, form.get("csrf_token")) or not user.is_team_lead:
        return _redirect("/lab")
    if ho65.get_baseline(db) and not _judged(form.get("confirm")):
        return _render_exercise(
            request, user, db, ho65.HO_653,
            ho65_error="A room baseline is already frozen. Tick the box to replace it (the old one is kept as the previous baseline).",
            status_code=422,
        )
    try:
        ho65.freeze_baseline(db, user)
    except ho65.ScoreError as exc:
        db.rollback()
        return _render_exercise(request, user, db, ho65.HO_653, ho65_error=str(exc), status_code=422)
    return _ho65_back(ho65.HO_653, notice="frozen")


@router.post(f"/lab/exercises/{ho65.HO_654}/ho65/freeze-abstention")
async def lab_ho65_freeze_abstention(
    request: Request,
    user: SessionUser = Depends(require_user),
    db: Session = Depends(get_db),
):
    """Trainer: store the HO-6.5.4 decline rate for HO-8.3.1 check 2."""
    if not assistant_allowed():
        return _fence(request, user)
    form = await request.form()
    if not csrf_valid(request, form.get("csrf_token")) or not user.is_team_lead:
        return _redirect("/lab")
    try:
        ho65.freeze_abstention(db, user)
    except ho65.ScoreError as exc:
        db.rollback()
        return _render_exercise(request, user, db, ho65.HO_654, ho65_error=str(exc), status_code=422)
    return _ho65_back(ho65.HO_654, notice="frozen_abstention")


@router.post("/lab/exercises/{exercise_id}/ho65/clear-room")
async def lab_ho65_clear_room(
    request: Request,
    exercise_id: str,
    user: SessionUser = Depends(require_user),
    db: Session = Depends(get_db),
):
    """Trainer: empty this exercise's shared Room Runs table (scores only, runs stay)."""
    if not assistant_allowed():
        return _fence(request, user)
    form = await request.form()
    if not csrf_valid(request, form.get("csrf_token")) or not user.is_team_lead:
        return _redirect("/lab")
    if exercise_id not in (ho65.HO_653, ho65.HO_654, ho65.HO_831):
        return _redirect("/lab")
    if not _judged(form.get("confirm")):
        return _render_exercise(
            request, user, db, exercise_id,
            ho65_error="Tick the box to confirm: every pair's scores in this room table are removed.",
            status_code=422,
        )
    try:
        ho65.clear_room(db, user, exercise_id)
    except ho65.ScoreError as exc:
        db.rollback()
        return _render_exercise(request, user, db, exercise_id, ho65_error=str(exc), status_code=422)
    return _ho65_back(exercise_id, notice="cleared")


def _ho65_csv(exercise_id: str, name: str, db: Session, user: SessionUser) -> PlainTextResponse:
    rows = ho65.room_rows(db, exercise_id)
    if name == "runs":
        header, body = ho65.runs_csv_rows(exercise_id, rows)
    elif name == "abstention" and exercise_id in (ho65.HO_654, ho65.HO_831):
        header, body = ho65.abstention_csv_rows(rows)
    elif name == "results" and exercise_id == ho65.HO_653:
        # HO-6.5.3 Results A1:B15, label in A, value in B.
        r = ho65.results_653(rows)
        header = ["Baseline results", ""]
        body = [
            ["Runs recorded (n)", r["n"]],
            ["Passes", r["passes"]],
            ["Pass rate", _ratio(r["rate"])],
            ["95% interval, lower (Wilson)", _ratio(r["lower"])],
            ["95% interval, upper (Wilson)", _ratio(r["upper"])],
            *[
                ["Round 1 pass rate (all questions, run 1)" if i == 1 else f"Round {i} pass rate", _ratio(v)]
                for i, v in enumerate(r["rounds"], 1)
            ],
            ["Observed spread between rounds (min to max)", _span(r["spread"])],
            ["Tolerance band (rule: the 95% interval)", _span(r["band"])],
            ["Questions that never passed", len(r["never_passed"])],
            ["Questions that sometimes failed", len(r["sometimes_failed"])],
        ]
    elif name == "results" and exercise_id == ho65.HO_654:
        # HO-6.5.4 Results A1:G20: variation table, then the band inputs B7:B9 as numbers
        # (the G-column verdicts read them), then the abstention block, label in A.
        baseline = ho65.get_baseline(db)
        r = ho65.results_654(rows, baseline, ho65.variation_runs(db))
        header = ["Variation", "Runs (n)", "Passes", "Pass rate", "95% lower (Wilson)", "95% upper (Wilson)", "Inside the baseline band?"]
        body = [
            [v["variation"], v["n"], v["passes"], _ratio(v["rate"]), _ratio(v["lower"]), _ratio(v["upper"]), v["verdict"]]
            for v in r["variations"]
        ]
        a = r["abstention"]
        body += [
            [],
            ["Baseline band from HO-6.5.3 (paste)"],
            ["Band lower", _ratio((baseline or {}).get("lower"))],
            ["Band upper", _ratio((baseline or {}).get("upper"))],
            ["Baseline pass rate", _ratio((baseline or {}).get("rate"))],
            [],
            ["Abstention (5 questions, 5 runs each)"],
            ["Runs", a["runs"]],
            ["Correct declines", a["correct"]],
            ["Wrong answers", a["wrong"]],
            ["Correct-decline rate", _ratio(a["rate"])],
            [],
            ["Sensitivity finding per variation (one sentence each)"],
            ["R1"],
            ["R2"],
            ["R4"],
        ]
    elif name == "results" and exercise_id == ho65.HO_831:
        baseline = ho65.get_baseline(db)
        r = ho65.results_831(rows, baseline, ho65.counted_evidence(db, rows))
        header = ["Comparison", ""]
        body = [
            ["Baseline pass rate (paste)", _ratio((baseline or {}).get("rate"))],
            ["Band lower", _ratio((baseline or {}).get("lower"))],
            ["Band upper", _ratio((baseline or {}).get("upper"))],
            ["Candidate runs recorded (n)", r["n"]],
            ["Candidate passes", r["passes"]],
            ["Candidate pass rate", _ratio(r["rate"])],
            ["95% interval, lower (Wilson)", _ratio(r["lower"])],
            ["95% interval, upper (Wilson)", _ratio(r["upper"])],
            ["Check 1: candidate rate ≥ band lower", r["check1_label"]],
            ["Baseline correct-decline rate (frozen)", _ratio(((baseline or {}).get("abstention") or {}).get("rate"))],
            ["Candidate correct declines", r["abstention"]["correct"]],
            ["Candidate abstention runs", r["abstention"]["runs"]],
            ["Candidate correct-decline rate", _ratio(r["abstention"]["rate"])],
            ["Check 2: candidate decline rate ≥ baseline", r["check2_label"]],
            ["Check 3: marker on every counted run", r["check3_label"]],
            ["Check 4: every citation supplied", r["check4_label"]],
            ["Gate (all four checks pass)", r["gate"]],
        ]
    elif name == "pinned" and exercise_id in (ho65.HO_653, ho65.HO_831):
        # HO-6.5.3 Pinned configuration A1:B9, row for row.
        target = workspace.build_context(db, user)
        pinned = ho65.workbook_pinned(
            repeat_runner.pinned_for_viewer(repeat_runner.pinned_configuration(target, db), faults_visible(user)),
            clock.now_display().date().isoformat(),
        )
        header = ["Pinned configuration (copy from the run page)", ""]
        body = [[k, v] for k, v in pinned.items()]
    else:
        return PlainTextResponse("Not found.", status_code=404)
    return _csv_response(_rows_csv(header, body), f"{exercise_id.lower()}-{name}.csv")


def _ratio(value) -> Any:
    return "" if value is None else round(value, 4)


def _span(pair) -> str:
    return "" if not pair else f"{stats.pct(pair[0])} to {stats.pct(pair[1])}"


@router.get("/lab/exercises/{exercise_id}/ho65/{name}.csv")
def lab_ho65_csv(
    exercise_id: str,
    name: str,
    user: SessionUser = Depends(require_user),
    db: Session = Depends(get_db),
):
    """The room's shared tabs in Input A layout: runs, results, abstention; pinned (6.5.3)."""
    if not assistant_allowed():
        return PlainTextResponse("Not available in this mode.", status_code=403)
    if not _ho65_guard(exercise_id):
        return PlainTextResponse("Not found.", status_code=404)
    return _ho65_csv(exercise_id, name, db, user)


def _running_kb_exercise(db: Session, user: SessionUser) -> str:
    """The KB exercise this login is running, else HO-1.2.1 (old /lab/knowledge-base forms)."""
    current = workspace.build_context(db, user).exercise_id
    return current if current in KB_EXERCISES else HO_121


# ---------------------------------------------------------------------- knowledge base (policy browser)


@router.get("/lab/knowledge-base")
def lab_knowledge_base(
    request: Request,
    policy: str | None = None,
    user: SessionUser = Depends(require_user),
    db: Session = Depends(get_db),
):
    if not assistant_allowed():
        return _fence(request, user)
    documents = kb_index.documents()
    selected = None
    if policy:
        selected = next((d for d in documents if d.policy_id == policy.upper()), None)
    if selected is None and documents:
        selected = next((d for d in documents if d.policy_id == "P02"), documents[0])
    return render(
        request,
        "lab_knowledge_base.html",
        user=user,
        active_nav="knowledge",
        documents=documents,
        selected=selected,
    )


@router.post("/lab/knowledge-base/build")
async def lab_knowledge_base_build(
    request: Request,
    user: SessionUser = Depends(require_user),
    db: Session = Depends(get_db),
):
    """Build lives on the exercise pages now; Knowledge base is a policy browser only."""
    if not assistant_allowed():
        return _fence(request, user)
    return _redirect(f"/lab/exercises/{_running_kb_exercise(db, user)}")


@router.post("/lab/knowledge-base/retrieve")
async def lab_knowledge_base_retrieve(
    request: Request,
    user: SessionUser = Depends(require_user),
    db: Session = Depends(get_db),
):
    """Retrieve lives on the exercise pages now; Knowledge base is a policy browser only."""
    if not assistant_allowed():
        return _fence(request, user)
    return _redirect(f"/lab/exercises/{_running_kb_exercise(db, user)}")


@router.get("/lab/knowledge-base/chunks.csv")
def lab_knowledge_base_chunks_csv(
    participant: str | None = None,
    user: SessionUser = Depends(require_user),
    db: Session = Depends(get_db),
):
    if not assistant_allowed():
        return PlainTextResponse("Knowledge Base not available in this mode.", status_code=403)
    target = _target_user(db, user, participant)
    body = kb_index.chunks_csv(db, target.user_id)
    return PlainTextResponse(
        body,
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="kb-chunks-{target.username}.csv"'},
    )


@router.get("/lab/knowledge-base/retrieval.csv")
def lab_knowledge_base_retrieval_csv(
    question: str = "",
    k: int = 3,
    participant: str | None = None,
    user: SessionUser = Depends(require_user),
    db: Session = Depends(get_db),
):
    if not assistant_allowed():
        return PlainTextResponse("Knowledge Base not available in this mode.", status_code=403)
    target = _target_user(db, user, participant)
    payload = kb_index.retrieve(db, target.user_id, question, k)
    body = kb_index.retrieval_csv(payload)
    return PlainTextResponse(
        body,
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="kb-retrieval-{target.username}.csv"'},
    )


# ---------------------------------------------------------------------- ingestion


@router.get("/lab/ingestion")
def lab_ingestion(
    request: Request,
    corpus: str = corpus_store.LIVE,
    user: SessionUser = Depends(require_user),
    db: Session = Depends(get_db),
):
    if not assistant_allowed():
        return _fence(request, user)
    if corpus not in corpus_store.corpus_ids():
        corpus = corpus_store.LIVE
    return render(
        request,
        "lab_ingestion.html",
        user=user,
        active_nav="lab",
        corpus_id=corpus,
        pack=corpus_store.pack_info(corpus),
        packs=_pack_rows(),
        documents=index_views.documents_view(db, corpus),
        metadata=index_views.metadata_view(db, corpus),
        reconciliation=index_views.reconciliation(db, corpus),
    )


@router.get("/lab/ingestion/diff")
def lab_ingestion_diff(
    request: Request,
    old: str = corpus_store.LIVE,
    new: str = "rev2",
    user: SessionUser = Depends(require_user),
    db: Session = Depends(get_db),
):
    if not assistant_allowed():
        return _fence(request, user)
    ids = corpus_store.corpus_ids()
    old = old if old in ids else corpus_store.LIVE
    new = new if new in ids else "rev2"
    return render(
        request,
        "lab_diff.html",
        user=user,
        active_nav="lab",
        packs=_pack_rows(),
        result=index_views.diff(db, old, new),
    )


# ---------------------------------------------------------------------- retrieval


@router.get("/lab/retrieval")
def lab_retrieval(
    request: Request,
    user: SessionUser = Depends(require_user),
    db: Session = Depends(get_db),
):
    if not assistant_allowed():
        return _fence(request, user)
    ctx = workspace.build_context(db, user)
    sweeps = list(
        db.execute(
            select(RunRecord)
            .where(RunRecord.kind == "sweep", RunRecord.user_id == user.user_id)
            .order_by(RunRecord.created_at.desc())
            .limit(10)
        ).scalars()
    )
    return render(
        request,
        "lab_retrieval.html",
        user=user,
        active_nav="lab",
        ctx=ctx,
        result=evaluation.retrieval_eval(db, ctx),
        sweeps=sweeps,
        error=None,
    )


@router.post("/lab/retrieval/sweep")
async def lab_sweep(
    request: Request,
    user: SessionUser = Depends(require_user),
    db: Session = Depends(get_db),
):
    if not assistant_allowed():
        return _fence(request, user)
    form = await request.form()
    if not csrf_valid(request, form.get("csrf_token")):
        return _redirect("/lab/retrieval")
    criteria = str(form.get("criteria") or "").strip()
    if len(criteria) < 15:
        ctx = workspace.build_context(db, user)
        return render(
            request,
            "lab_retrieval.html",
            user=user,
            active_nav="lab",
            ctx=ctx,
            result=evaluation.retrieval_eval(db, ctx),
            sweeps=[],
            error="Write the comparison criteria before running the sweep (at least one sentence).",
            status_code=422,
        )
    run_id = await run_in_threadpool(
        evaluation.topk_sweep,
        db, user, criteria=criteria, request_id=getattr(request.state, "request_id", "-"), mode=current_mode()
    )
    return _redirect(f"/lab/sweeps/{run_id}")


@router.get("/lab/sweeps/{run_id}")
def lab_sweep_result(
    request: Request,
    run_id: str,
    user: SessionUser = Depends(require_user),
    db: Session = Depends(get_db),
):
    if not assistant_allowed():
        return _fence(request, user)
    record = pipeline.visible_run(db, user, run_id)
    if record is None or record.kind != "sweep":
        return _not_found(request, user, run_id)
    return render(request, "lab_sweep.html", user=user, active_nav="lab", record=record, sweep=record.payload)


# ------------------------------------------------------------------------- repeat


@router.get("/lab/repeat")
def lab_repeat(
    request: Request,
    user: SessionUser = Depends(require_user),
    db: Session = Depends(get_db),
):
    if not assistant_allowed():
        return _fence(request, user)
    jobs = list(
        db.execute(
            select(RunRecord)
            .where(RunRecord.kind == "repeat", RunRecord.user_id == user.user_id)
            .order_by(RunRecord.created_at.desc())
            .limit(15)
        ).scalars()
    )
    return render(
        request,
        "lab_repeat.html",
        user=user,
        active_nav="lab",
        jobs=jobs,
        rule=evaluation.EQUIVALENCE_RULE,
        ctx=workspace.build_context(db, user),
        error=None,
        form={},
    )


@router.post("/lab/repeat")
async def lab_repeat_start(
    request: Request,
    user: SessionUser = Depends(require_user),
    db: Session = Depends(get_db),
):
    if not assistant_allowed():
        return _fence(request, user)
    form = await request.form()
    if not csrf_valid(request, form.get("csrf_token")):
        return _redirect("/lab/repeat")
    question = str(form.get("question") or "").strip()
    try:
        runs = int(form.get("runs") or 0)
        concurrency = int(form.get("concurrency") or 1)
        threshold = float(form.get("band_threshold") or 0) / 100
        band_text = str(form.get("band_text") or "").strip()
        if not question:
            raise ValueError("Enter the question to repeat.")
        if not 1 <= runs <= 30:
            raise ValueError("Runs must be between 1 and 30.")
        if not 1 <= concurrency <= 4:
            raise ValueError("Concurrency must be between 1 and 4.")
        if not 0 < threshold <= 1:
            raise ValueError("Declare the band before running: an equivalence rate between 1 and 100 per cent.")
        if not band_text:
            raise ValueError("Write the band as a sentence before running, e.g. 'semantic equivalence ≥ 97% over 30 runs'.")
    except ValueError as exc:
        jobs = []
        return render(
            request,
            "lab_repeat.html",
            user=user,
            active_nav="lab",
            jobs=jobs,
            rule=evaluation.EQUIVALENCE_RULE,
            ctx=workspace.build_context(db, user),
            error=str(exc),
            form=dict(form),
            status_code=422,
        )
    baseline = str(form.get("baseline_run_id") or "").strip().upper() or None
    job_id = await run_in_threadpool(
        evaluation.start_repeat,
        db,
        user,
        question=question,
        runs=runs,
        concurrency=concurrency,
        band_threshold=threshold,
        band_text=band_text,
        baseline_run_id=baseline,
        request_id=getattr(request.state, "request_id", "-"),
        mode=current_mode(),
    )
    return _redirect(f"/lab/repeat/{job_id}")


@router.get("/lab/repeat/{job_id}")
def lab_repeat_job(
    request: Request,
    job_id: str,
    user: SessionUser = Depends(require_user),
    db: Session = Depends(get_db),
):
    if not assistant_allowed():
        return _fence(request, user)
    record = pipeline.visible_run(db, user, job_id)
    if record is None or record.kind != "repeat":
        return _not_found(request, user, job_id)
    return render(request, "lab_repeat_job.html", user=user, active_nav="lab", record=record, job=record.payload)


# --------------------------------------------------------------------------- runs


@router.get("/lab/runs")
def lab_runs(
    request: Request,
    scope: str = "mine",
    kind: str = "",
    user: SessionUser = Depends(require_user),
    db: Session = Depends(get_db),
):
    if not assistant_allowed():
        return _fence(request, user)
    stmt = select(RunRecord).order_by(RunRecord.created_at.desc(), RunRecord.run_id.desc()).limit(200)
    if not (user.is_team_lead and scope == "all"):
        stmt = stmt.where(RunRecord.user_id == user.user_id)
    if kind:
        stmt = stmt.where(RunRecord.kind == kind)
    rows = list(db.execute(stmt).scalars())
    return render(request, "lab_runs.html", user=user, active_nav="lab", rows=rows, scope=scope, kind=kind)


@router.get("/lab/runs/{run_id}/export.json")
def lab_run_export(run_id: str, user: SessionUser = Depends(require_user), db: Session = Depends(get_db)):
    record = pipeline.visible_run(db, user, run_id)
    if record is None:
        return JSONResponse({"error": {"code": "NOT_FOUND", "message": f"Run {run_id.upper()} was not found."}}, status_code=404)
    bundle = {
        "run_id": record.run_id,
        "request_id": record.request_id,
        "mode": record.mode,
        "kind": record.kind,
        "user_id": record.user_id,
        "conversation_id": record.conversation_id,
        "created_at": record.created_at.isoformat(),
        **(record.payload or {}),
    }
    # Participants must not see full switch names or guardrail.trainer (Seeded Defects Note O7).
    bundle = scrub_run_export(bundle, for_trainer=user.is_team_lead)
    return JSONResponse(
        bundle,
        headers={"Content-Disposition": f'attachment; filename="{record.run_id}.json"'},
    )


# ------------------------------------------------------------------- prompts/rules


@router.get("/lab/prompts")
def lab_prompts(
    request: Request,
    old: str | None = None,
    new: str | None = None,
    user: SessionUser = Depends(require_user),
):
    if not assistant_allowed():
        return _fence(request, user)
    available = prompts.versions()
    new = new if new in available else available[0]
    old = old if old in available else (available[1] if len(available) > 1 else available[0])
    return render(
        request,
        "lab_prompts.html",
        user=user,
        active_nav="lab",
        versions=[prompts.get("BPC-SYS", v) for v in available],
        current=prompts.current_version(),
        old=old,
        new=new,
        diff=prompts.diff("BPC-SYS", old, new),
    )


@router.get("/lab/rules")
def lab_rules(
    request: Request,
    saved: str | None = None,
    user: SessionUser = Depends(require_user),
    db: Session = Depends(get_db),
):
    if not assistant_allowed():
        return _fence(request, user)
    return render(request, "lab_rules.html", user=user, active_nav="lab", rules=workspace.local_rules(db), saved=saved)


@router.post("/lab/rules")
async def lab_rules_save(
    request: Request,
    user: SessionUser = Depends(require_user),
    db: Session = Depends(get_db),
):
    if not assistant_allowed():
        return _fence(request, user)
    form = await request.form()
    if not csrf_valid(request, form.get("csrf_token")) or not user.is_team_lead:
        return _redirect("/lab/rules")
    key = str(form.get("key") or "")
    text = str(form.get("text") or "")
    if key in workspace.DEFAULT_LOCAL_RULES and text.strip():
        workspace.save_local_rule(db, user, key, text)
    return _redirect("/lab/rules?saved=1")


def _not_found(request: Request, user: SessionUser, run_id: str):
    return render(
        request,
        "not_found.html",
        user=user,
        active_nav="lab",
        heading="Run not found",
        message=f"No run {run_id.upper()} is available to you.",
        back_label="Back to the Lab",
        back_href=url_for_path("/lab"),
        status_code=404,
    )


def pretty(value: Any) -> str:
    return json.dumps(value, indent=2, ensure_ascii=False, default=str)


@router.get("/lab/readiness")
def lab_readiness(
    request: Request,
    user: SessionUser = Depends(require_user),
    db: Session = Depends(get_db),
):
    """The last `bp readiness` report: does the live model show each exercise's behaviour?"""
    from app.genai import readiness

    if not assistant_allowed():
        return _fence(request, user)
    return render(
        request,
        "lab_readiness.html",
        user=user,
        active_nav="lab",
        report=readiness.last_report(db),
        checks=readiness.load_checks(),
    )
