"""Evaluation API: the metered judge endpoint and evaluation datasets and jobs.

/api/v1/llm/*   OpenAI-compatible chat completions and embeddings for evaluation
                frameworks. Authenticate with an eval-job token (the runner) or a normal
                API token (a participant's own notebook or script). Every call is metered
                to that person and checked against their quota.
/api/v1/eval/*  question sets, datasets (build, from runs, export) and runner jobs.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, PlainTextResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.api.auth_tokens import bearer_token, resolve_api_user
from app.api.deps import get_request_id, require_api_user
from app.api.errors import error_response
from app.assistant.modes import assistant_allowed, current_mode
from app.auth import SessionUser
from app.db import get_db
from app.genai import eval_dataset, eval_jobs
from app.services.errors import ServiceError

from app.routes.lab_eval import _public_base  # noqa: E402

llm_router = APIRouter(tags=["evaluation"], prefix="/llm")
eval_router = APIRouter(tags=["evaluation"], prefix="/eval")


def _openai_error(message: str, status: int, code: str) -> JSONResponse:
    """Errors in the OpenAI shape, so framework clients report them sensibly."""
    return JSONResponse({"error": {"message": message, "type": "invalid_request_error" if status < 500 else "api_error", "code": code}}, status_code=status)


def _judge_caller(request: Request, db: Session) -> tuple[str, str | None, str] | None:
    """(user_id, job_id, purpose) for a job token or a signed-in API user."""
    token = bearer_token(request)
    data = eval_jobs.read_token(token) if token else None
    if data:
        return data["user_id"], data["job_id"], f"judge.{data.get('tool') or 'job'}"
    user = resolve_api_user(request, db)
    if user is not None:
        return user.user_id, None, "judge.direct"
    return None


async def _proxy(request: Request, db: Session, call) -> JSONResponse:
    from app.genai import gateway, metering

    if not assistant_allowed():
        return _openai_error(f"The judge endpoint needs an assistant mode; current mode is {current_mode()}.", 404, "MODE_FENCE")
    caller = _judge_caller(request, db)
    if caller is None:
        return _openai_error("A valid bearer token is required.", 401, "UNAUTHORIZED")
    try:
        body = await request.json()
    except ValueError:
        return _openai_error("The body must be JSON.", 400, "VALIDATION_ERROR")
    if not isinstance(body, dict):
        return _openai_error("The body must be a JSON object.", 400, "VALIDATION_ERROR")
    if body.get("stream"):
        return _openai_error("Streaming is not supported on the judge endpoint; send stream=false.", 400, "STREAM_UNSUPPORTED")
    user_id, job_id, purpose = caller
    request_id = getattr(request.state, "request_id", None)

    def run() -> dict[str, Any]:
        with metering.scope(user_id=user_id, run_id=job_id, request_id=request_id, purpose=purpose):
            return call(body)

    try:
        return JSONResponse(await run_in_threadpool(run))
    except ServiceError as exc:
        return _openai_error(exc.message, exc.status_code, exc.code)
    except gateway.QuotaExceeded as exc:
        return _openai_error(str(exc), 429, "QUOTA_EXCEEDED")
    except gateway.GatewayError as exc:
        return _openai_error(str(exc), 502, "MODEL_UNAVAILABLE")


@llm_router.post("/chat/completions")
async def judge_chat(request: Request, db: Session = Depends(get_db)):
    from app.genai import gateway

    return await _proxy(request, db, gateway.proxy_chat)


@llm_router.post("/embeddings")
async def judge_embeddings(request: Request, db: Session = Depends(get_db)):
    from app.genai import gateway

    return await _proxy(request, db, gateway.proxy_embeddings)


@llm_router.get("/models")
def judge_models(request: Request, db: Session = Depends(get_db)):
    from app.config import get_settings

    if _judge_caller(request, db) is None:
        return _openai_error("A valid bearer token is required.", 401, "UNAUTHORIZED")
    s = get_settings()
    ids = sorted({s.effective_judge_model, s.llm_model, s.embed_model})
    return {"object": "list", "data": [{"id": i, "object": "model", "owned_by": "bankpolicy"} for i in ids]}


# ------------------------------------------------------------------ evaluation


class BuildBody(BaseModel):
    set_id: str = Field(min_length=1)


class FromRunsBody(BaseModel):
    run_ids: list[str] = Field(min_length=1)


class JobBody(BaseModel):
    dataset_id: str = Field(min_length=1)
    tool: str = Field(min_length=1)
    options: dict[str, Any] | None = None


class CallbackBody(BaseModel):
    status: str
    progress: dict[str, Any] | None = None
    result: dict[str, Any] | None = None
    error: str | None = None
    versions: dict[str, Any] | None = None


def _fence(request: Request):
    if assistant_allowed():
        return None
    return error_response(request, code="MODE_FENCE", message=f"Evaluation needs rag, agent or multi_agent mode. Current mode is {current_mode()}.", status_code=404)


@eval_router.get("/sets")
def list_sets(request: Request, user: SessionUser = Depends(require_api_user)):
    fenced = _fence(request)
    if fenced is not None:
        return fenced
    return [
        {"set_id": s["id"], "kind": s["kind"], "title": s.get("title"), "items": len(eval_dataset.items(s))}
        for s in eval_dataset.question_sets().values()
    ]


@eval_router.post("/datasets", status_code=201)
async def build_dataset(
    request: Request, body: BuildBody, user: SessionUser = Depends(require_api_user),
    db: Session = Depends(get_db), rid: str = Depends(get_request_id),
):
    """Run a question set in the caller's workspace (background); poll the dataset."""
    fenced = _fence(request)
    if fenced is not None:
        return fenced
    dataset_id = await run_in_threadpool(eval_dataset.start_build, db, user, body.set_id, request_id=rid, mode=current_mode())
    return eval_dataset.meta(eval_dataset.visible(db, user, dataset_id))


@eval_router.post("/datasets/from-runs", status_code=201)
def dataset_from_runs(
    request: Request, body: FromRunsBody, user: SessionUser = Depends(require_api_user),
    db: Session = Depends(get_db), rid: str = Depends(get_request_id),
):
    fenced = _fence(request)
    if fenced is not None:
        return fenced
    dataset_id = eval_dataset.from_runs(db, user, body.run_ids, request_id=rid, mode=current_mode())
    return eval_dataset.meta(eval_dataset.visible(db, user, dataset_id))


@eval_router.get("/datasets")
def list_datasets(request: Request, user: SessionUser = Depends(require_api_user), db: Session = Depends(get_db)):
    fenced = _fence(request)
    if fenced is not None:
        return fenced
    return [eval_dataset.meta(r) for r in eval_dataset.listing(db, user)]


def _dataset(request: Request, db: Session, user: SessionUser, dataset_id: str):
    record = eval_dataset.visible(db, user, dataset_id)
    if record is None:
        return None, error_response(request, code="NOT_FOUND", message=f"Dataset {dataset_id.upper()} was not found.", status_code=404)
    return record, None


@eval_router.get("/datasets/{dataset_id}")
def get_dataset(request: Request, dataset_id: str, user: SessionUser = Depends(require_api_user), db: Session = Depends(get_db)):
    fenced = _fence(request)
    if fenced is not None:
        return fenced
    record, missing = _dataset(request, db, user, dataset_id)
    if missing is not None:
        return missing
    return {**eval_dataset.meta(record), "rows_data": eval_dataset.ordered_rows(record)}


@eval_router.get("/datasets/{dataset_id}/export")
def export_dataset(
    request: Request, dataset_id: str, format: str = "jsonl",
    user: SessionUser = Depends(require_api_user), db: Session = Depends(get_db),
):
    fenced = _fence(request)
    if fenced is not None:
        return fenced
    record, missing = _dataset(request, db, user, dataset_id)
    if missing is not None:
        return missing
    if format == "csv":
        body, media = eval_dataset.to_csv(record), "text/csv"
    else:
        body, media = eval_dataset.to_jsonl(record), "application/x-ndjson"
    name = f"{record.run_id.lower()}-{(record.payload or {}).get('set_id') or 'runs'}.{ 'csv' if format == 'csv' else 'jsonl'}"
    return PlainTextResponse(body, media_type=media, headers={"Content-Disposition": f'attachment; filename="{name}"'})


@eval_router.get("/datasets/{dataset_id}/deepeval-tests")
def dataset_deepeval_tests(request: Request, dataset_id: str, user: SessionUser = Depends(require_api_user), db: Session = Depends(get_db)):
    """The dataset as a runnable DeepEval pytest file (judge calls billed to the runner of it)."""
    from app.config import get_settings
    from app.genai import deepeval_export

    fenced = _fence(request)
    if fenced is not None:
        return fenced
    record, missing = _dataset(request, db, user, dataset_id)
    if missing is not None:
        return missing
    body = deepeval_export.render(
        record, eval_dataset.ordered_rows(record), eval_dataset.meta(record),
        base_url=_public_base(request), judge_model=get_settings().effective_judge_model,
    )
    return PlainTextResponse(body, media_type="text/x-python", headers={"Content-Disposition": f'attachment; filename="{deepeval_export.filename(record)}"'})


@eval_router.get("/datasets/{dataset_id}/promptfoo-config")
def dataset_promptfoo_config(request: Request, dataset_id: str, user: SessionUser = Depends(require_api_user), db: Session = Depends(get_db)):
    """The dataset as a promptfoo config (live black-box tests, run with your own token)."""
    from app.routes.lab_eval import _promptfoo_file

    fenced = _fence(request)
    if fenced is not None:
        return fenced
    record, missing = _dataset(request, db, user, dataset_id)
    if missing is not None:
        return missing
    return _promptfoo_file(request, record)


@eval_router.get("/runner")
def runner(request: Request, user: SessionUser = Depends(require_api_user)):
    fenced = _fence(request)
    if fenced is not None:
        return fenced
    return {**eval_jobs.runner_status(), "tools_offered": eval_jobs.TOOLS}


@eval_router.post("/jobs", status_code=201)
async def start_job(
    request: Request, body: JobBody, user: SessionUser = Depends(require_api_user),
    db: Session = Depends(get_db), rid: str = Depends(get_request_id),
):
    fenced = _fence(request)
    if fenced is not None:
        return fenced
    record = await run_in_threadpool(eval_jobs.start, db, user, body.dataset_id, body.tool, options=body.options, request_id=rid, mode=current_mode())
    return {"job_id": record.run_id, **(record.payload or {})}


@eval_router.get("/jobs/{job_id}")
def get_job(request: Request, job_id: str, user: SessionUser = Depends(require_api_user), db: Session = Depends(get_db)):
    fenced = _fence(request)
    if fenced is not None:
        return fenced
    record = eval_jobs.visible(db, user, job_id)
    if record is None:
        return error_response(request, code="NOT_FOUND", message=f"Job {job_id.upper()} was not found.", status_code=404)
    return {"job_id": record.run_id, **(record.payload or {})}


@eval_router.post("/jobs/{job_id}/callback")
def job_callback(request: Request, job_id: str, body: CallbackBody, db: Session = Depends(get_db)):
    """The runner's progress and result. Authenticated by the job's own token only."""
    token = bearer_token(request)
    data = eval_jobs.read_token(token) if token else None
    if data is None:
        return error_response(request, code="UNAUTHORIZED", message="A valid job token is required.", status_code=401)
    return eval_jobs.callback(db, job_id, data, body.model_dump())
