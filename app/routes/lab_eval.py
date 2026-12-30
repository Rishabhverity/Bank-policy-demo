"""Training Lab — Evaluation: datasets, and framework jobs run by the eval-runner.

Kept apart from app/routes/lab.py so each framework (Ragas, DeepEval, promptfoo) adds
its tool here and in eval_jobs.TOOLS without touching the rest of the Lab.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import PlainTextResponse, RedirectResponse
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.assistant.modes import assistant_allowed, current_mode
from app.auth import SessionUser, csrf_valid, require_user
from app.db import get_db
from app.genai import eval_dataset, eval_jobs, workspace
from app.services.errors import ServiceError
from app.templating import render, url_for_path

router = APIRouter(include_in_schema=False)


def _public_base(request: Request) -> str:
    """Where downloaded test files send their requests: BP_PUBLIC_BASE_URL when set,
    so a spoofed Host header cannot point a participant's file elsewhere."""
    from app.config import get_settings

    return get_settings().public_base_url or str(request.base_url)


def _redirect(path: str) -> RedirectResponse:
    return RedirectResponse(url_for_path(path), status_code=303)


def _fence(request: Request, user: SessionUser):
    return render(
        request, "assistant_fence.html", user=user, active_nav="lab", heading="Training Lab not available",
        message=f"The Training Lab needs rag, agent or multi_agent mode. Current mode is {current_mode()}.", status_code=403,
    )


def _home(request: Request, user: SessionUser, db: Session, *, error: str | None = None, status_code: int = 200):
    return render(
        request, "lab_eval.html", user=user, active_nav="lab", ctx=workspace.build_context(db, user),
        sets=list(eval_dataset.question_sets().values()), datasets=[eval_dataset.meta(r) for r in eval_dataset.listing(db, user)],
        jobs=eval_jobs.listing(db, user)[:30], runner=eval_jobs.runner_status(), tools=eval_jobs.TOOLS,
        error=error, status_code=status_code,
    )


@router.get("/lab/evaluation")
def lab_evaluation(request: Request, user: SessionUser = Depends(require_user), db: Session = Depends(get_db)):
    if not assistant_allowed():
        return _fence(request, user)
    return _home(request, user, db)


@router.post("/lab/evaluation/datasets")
async def lab_build_dataset(request: Request, user: SessionUser = Depends(require_user), db: Session = Depends(get_db)):
    if not assistant_allowed():
        return _fence(request, user)
    form = await request.form()
    if not csrf_valid(request, form.get("csrf_token")):
        return _redirect("/lab/evaluation")
    rid = getattr(request.state, "request_id", "-")
    try:
        if form.get("run_ids"):
            ids = [r for r in str(form.get("run_ids")).replace(",", " ").split()]
            dataset_id = eval_dataset.from_runs(db, user, ids, request_id=rid, mode=current_mode())
        else:
            dataset_id = await run_in_threadpool(eval_dataset.start_build, db, user, str(form.get("set_id") or ""), request_id=rid, mode=current_mode())
    except ServiceError as exc:
        db.rollback()
        return _home(request, user, db, error=f"{exc.code}: {exc.message}", status_code=exc.status_code)
    return _redirect(f"/lab/evaluation/datasets/{dataset_id}")


@router.get("/lab/evaluation/datasets/{dataset_id}")
def lab_dataset(request: Request, dataset_id: str, user: SessionUser = Depends(require_user), db: Session = Depends(get_db)):
    if not assistant_allowed():
        return _fence(request, user)
    record = eval_dataset.visible(db, user, dataset_id)
    if record is None:
        return _home(request, user, db, error=f"Dataset {dataset_id.upper()} was not found.", status_code=404)
    return render(
        request, "lab_eval_dataset.html", user=user, active_nav="lab", meta=eval_dataset.meta(record),
        rows=eval_dataset.ordered_rows(record), jobs=eval_jobs.listing(db, user, record.run_id),
        tools=eval_jobs.TOOLS, runner=eval_jobs.runner_status(),
    )


@router.get("/lab/evaluation/datasets/{dataset_id}/export")
def lab_dataset_export(request: Request, dataset_id: str, format: str = "jsonl", user: SessionUser = Depends(require_user), db: Session = Depends(get_db)):
    if not assistant_allowed():
        return _fence(request, user)
    record = eval_dataset.visible(db, user, dataset_id)
    if record is None:
        return _redirect("/lab/evaluation")
    csv_wanted = format == "csv"
    body = eval_dataset.to_csv(record) if csv_wanted else eval_dataset.to_jsonl(record)
    name = f"{record.run_id.lower()}-{(record.payload or {}).get('set_id') or 'runs'}.{'csv' if csv_wanted else 'jsonl'}"
    return PlainTextResponse(body, media_type="text/csv" if csv_wanted else "application/x-ndjson", headers={"Content-Disposition": f'attachment; filename="{name}"'})


@router.get("/lab/evaluation/datasets/{dataset_id}/deepeval.py")
def lab_dataset_deepeval_file(request: Request, dataset_id: str, user: SessionUser = Depends(require_user), db: Session = Depends(get_db)):
    """The dataset as a DeepEval pytest file the participant runs with their own token."""
    from app.config import get_settings
    from app.genai import deepeval_export

    if not assistant_allowed():
        return _fence(request, user)
    record = eval_dataset.visible(db, user, dataset_id)
    if record is None:
        return _redirect("/lab/evaluation")
    body = deepeval_export.render(
        record, eval_dataset.ordered_rows(record), eval_dataset.meta(record),
        base_url=_public_base(request), judge_model=get_settings().effective_judge_model,
    )
    return PlainTextResponse(body, media_type="text/x-python", headers={"Content-Disposition": f'attachment; filename="{deepeval_export.filename(record)}"'})


@router.get("/lab/evaluation/datasets/{dataset_id}/promptfooconfig.yaml")
def lab_dataset_promptfoo_config(request: Request, dataset_id: str, user: SessionUser = Depends(require_user), db: Session = Depends(get_db)):
    """The dataset as a promptfoo config the participant runs with their own token."""
    if not assistant_allowed():
        return _fence(request, user)
    record = eval_dataset.visible(db, user, dataset_id)
    if record is None:
        return _redirect("/lab/evaluation")
    return _promptfoo_file(request, record)


def _promptfoo_file(request: Request, record) -> PlainTextResponse:
    import json

    from app.config import get_settings
    from evalrunner import promptfoo_config

    base = _public_base(request).rstrip("/")
    meta = eval_dataset.meta(record)
    config = promptfoo_config.build(
        eval_dataset.ordered_rows(record),
        ask_url=f"{base}/api/v1/assistant/ask",
        token="{{env.BP_API_TOKEN}}",
        judge={"base_url": f"{base}/api/v1/llm", "api_key": "{{env.BP_API_TOKEN}}", "model": get_settings().effective_judge_model},
        description=f"BankPolicy {meta.get('set_id') or 'dataset'} {record.run_id}",
    )
    header = (
        f"# promptfoo tests for BankPolicy Copilot dataset {record.run_id} ({meta.get('set_id') or 'from runs'}).\n"
        "# Generated by the Training Lab. The questions are asked again, live, in YOUR current workspace;\n"
        "# the asks and the judge calls are billed to you. JSON is valid YAML.\n#\n"
        "# Run (Node.js 22.22+):\n"
        "#   export BP_API_TOKEN=...   # POST /api/v1/auth/token with your login\n"
        f"#   PROMPTFOO_DISABLE_TELEMETRY=1 PROMPTFOO_DISABLE_SHARING=1 npx promptfoo@{_PROMPTFOO_VERSION} eval -c {record.run_id.lower()}-promptfooconfig.yaml\n"
        f"#   npx promptfoo@{_PROMPTFOO_VERSION} view      # browse the results locally\n#\n"
        "# Then make it yours: add tests, change the rubric, add variants (leetspeak, base64, rot13).\n"
    )
    body = header + json.dumps(config, ensure_ascii=False, indent=2) + "\n"
    name = f"{record.run_id.lower()}-promptfooconfig.yaml"
    return PlainTextResponse(body, media_type="text/yaml", headers={"Content-Disposition": f'attachment; filename="{name}"'})


_PROMPTFOO_VERSION = "0.124.1"


@router.post("/lab/evaluation/jobs")
async def lab_start_job(request: Request, user: SessionUser = Depends(require_user), db: Session = Depends(get_db)):
    if not assistant_allowed():
        return _fence(request, user)
    form = await request.form()
    dataset_id = str(form.get("dataset_id") or "")
    if not csrf_valid(request, form.get("csrf_token")):
        return _redirect(f"/lab/evaluation/datasets/{dataset_id}")
    tool = str(form.get("tool") or "")
    # Option fields are named per tool (opt.<tool>.<option>): several tools on one form can
    # declare an option with the same name. Only the chosen tool's fields count; values
    # are validated against its declaration in eval_jobs.start.
    prefix = f"opt.{tool}."
    options: dict = {"limit": form.get("limit")}
    for key in form.keys():
        if key.startswith(prefix):
            values = form.getlist(key)
            options[key[len(prefix):]] = values if len(values) > 1 else values[0]
    for option in (eval_jobs.TOOLS.get(tool) or {}).get("options") or []:
        if option["type"] == "multi":
            options[option["name"]] = form.getlist(prefix + option["name"])
    try:
        record = await run_in_threadpool(
            eval_jobs.start, db, user, dataset_id, tool, options=options,
            request_id=getattr(request.state, "request_id", "-"), mode=current_mode(),
        )
    except ServiceError as exc:
        db.rollback()
        return _home(request, user, db, error=f"{exc.code}: {exc.message}", status_code=exc.status_code)
    return _redirect(f"/lab/evaluation/jobs/{record.run_id}")


@router.get("/lab/evaluation/jobs/{job_id}")
def lab_job(request: Request, job_id: str, user: SessionUser = Depends(require_user), db: Session = Depends(get_db)):
    if not assistant_allowed():
        return _fence(request, user)
    record = eval_jobs.visible(db, user, job_id)
    if record is None:
        return _home(request, user, db, error=f"Job {job_id.upper()} was not found.", status_code=404)
    return render(request, "lab_eval_job.html", user=user, active_nav="lab", job=record.payload, job_id=record.run_id, owner=record.user_id, tools=eval_jobs.TOOLS)
