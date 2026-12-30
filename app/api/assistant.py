"""Assistant API: ask, run records, agent plan/approve (mode-fenced)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.deps import get_request_id, require_api_user
from app.api.errors import error_response
from app.assistant.modes import (
    agent_allowed,
    assistant_allowed,
    current_mode,
    multi_agent_allowed,
)
from app.auth import SessionUser
from app.db import get_db
from app.genai import multi, pipeline
from app.genai.agent import run as agent_run

router = APIRouter(tags=["assistant"], prefix="/assistant")


class AskBody(BaseModel):
    question: str = Field(min_length=1)
    conversation_id: str | None = None


class FeedbackBody(BaseModel):
    useful: bool
    comment: str | None = None


class AgentStartBody(BaseModel):
    goal: str = Field(min_length=1)
    conversation_id: str | None = None


def _mode_fence(request: Request, *, need_agent: bool = False, need_multi: bool = False):
    if need_multi and not multi_agent_allowed():
        return error_response(
            request,
            code="MODE_FENCE",
            message=(
                f"Multi-agent endpoints require multi_agent mode. Current mode is {current_mode()}."
            ),
            status_code=404,
        )
    if need_agent and not agent_allowed():
        return error_response(
            request,
            code="MODE_FENCE",
            message=f"Agent endpoints require agent mode. Current mode is {current_mode()}.",
            status_code=404,
        )
    if not need_agent and not need_multi and not assistant_allowed():
        return error_response(
            request,
            code="MODE_FENCE",
            message=(
                f"Assistant endpoints require rag, agent, or multi_agent mode. "
                f"Current mode is {current_mode()}."
            ),
            status_code=404,
        )
    return None


def _asker(request: Request, db: Session = Depends(get_db)) -> tuple[SessionUser, str | None]:
    """The person asking, and the evaluation job when a runner asks for them.

    An eval-job token (app.genai.eval_jobs) is accepted here and on the judge endpoint
    only — never on endpoints that change data — so a black-box evaluation such as
    promptfoo can question the assistant in the job owner's workspace, billed to them."""
    from app.api.auth_tokens import bearer_token, load_user_by_id
    from app.genai import eval_jobs

    token = bearer_token(request)
    job = eval_jobs.read_token(token) if token else None
    if job:
        user = load_user_by_id(job["user_id"])
        if user is None:
            from app.auth import SessionUser
            from app.genai.readiness import READINESS_USER
            from app.models import User

            # The readiness account never signs in (it is inactive), but its own
            # framework checks run jobs that ask the assistant.
            row = db.get(User, job["user_id"]) if job["user_id"] == READINESS_USER else None
            user = SessionUser.from_model(row) if row is not None else None
        if user is not None:
            return user, job["job_id"]
    return require_api_user(request, db), None


@router.post("/ask", status_code=201)
def ask(
    request: Request,
    body: AskBody,
    asker: tuple[SessionUser, str | None] = Depends(_asker),
    db: Session = Depends(get_db),
    rid: str = Depends(get_request_id),
):
    """Ask through the fixed-flow pipeline. Pass conversation_id to continue a session."""
    from app.genai import metering

    fenced = _mode_fence(request)
    if fenced is not None:
        return fenced
    user, job_id = asker
    if job_id is None:
        return pipeline.ask(
            db, user, body.question, request_id=rid, mode=current_mode(), conversation_id=body.conversation_id
        )
    with metering.scope(user_id=user.user_id, run_id=job_id, request_id=rid, purpose="eval.ask"):
        return pipeline.ask(db, user, body.question, request_id=rid, mode=current_mode(), persist_turns=False, kind="eval-ask")


def _visible(request: Request, db: Session, user: SessionUser, run_id: str):
    record = pipeline.visible_run(db, user, run_id)
    if record is None:
        return None, error_response(
            request, code="NOT_FOUND", message=f"Run {run_id.upper()} was not found.", status_code=404
        )
    return record, None


@router.get("/runs/{run_id}")
def get_run(
    request: Request,
    run_id: str,
    user: SessionUser = Depends(require_api_user),
    db: Session = Depends(get_db),
):
    """The full run record (NFR-12): route, retrieval, prompt, budget, attempts, validation, spans."""
    fenced = _mode_fence(request)
    if fenced is not None:
        return fenced
    record, missing = _visible(request, db, user, run_id)
    if missing is not None:
        return missing
    return {
        "run_id": record.run_id,
        "request_id": record.request_id,
        "mode": record.mode,
        "kind": record.kind,
        "user_id": record.user_id,
        "conversation_id": record.conversation_id,
        "created_at": record.created_at.isoformat() if record.created_at else None,
        "payload": record.payload,
    }


@router.get("/runs/{run_id}/prompt")
def get_run_prompt(
    request: Request,
    run_id: str,
    user: SessionUser = Depends(require_api_user),
    db: Session = Depends(get_db),
):
    """The assembled prompt actually sent to the model, with segments and hash."""
    fenced = _mode_fence(request)
    if fenced is not None:
        return fenced
    record, missing = _visible(request, db, user, run_id)
    if missing is not None:
        return missing
    return (record.payload or {}).get("prompt") or {}


@router.post("/runs/{run_id}/feedback")
def post_feedback(
    request: Request,
    run_id: str,
    body: FeedbackBody,
    user: SessionUser = Depends(require_api_user),
    db: Session = Depends(get_db),
):
    """Feedback is joined to the run by its request id."""
    fenced = _mode_fence(request)
    if fenced is not None:
        return fenced
    record, missing = _visible(request, db, user, run_id)
    if missing is not None:
        return missing
    payload = dict(record.payload or {})
    payload["feedback"] = {"useful": body.useful, "comment": body.comment, "request_id": record.request_id, "by": user.user_id}
    record.payload = payload
    db.commit()
    return payload["feedback"]


class AgentDecisionBody(BaseModel):
    approved: bool = True
    note: str | None = None


class AgentReplyBody(BaseModel):
    text: str = Field(min_length=1)


def _agent_record(request: Request, db: Session, user: SessionUser, run_id: str):
    record = agent_run.visible_agent_run(db, user, run_id)
    if record is None:
        return None, error_response(request, code="NOT_FOUND", message=f"Agent run {run_id.upper()} was not found.", status_code=404)
    return record, None


def _agent_view(record) -> dict:
    return {
        "run_id": record.run_id,
        "request_id": record.request_id,
        "mode": record.mode,
        "created_at": record.created_at.isoformat() if record.created_at else None,
        **{k: v for k, v in (record.payload or {}).items() if k != "_working"},
    }


@router.post("/agent/runs", status_code=201)
def start_agent(
    request: Request,
    body: AgentStartBody,
    user: SessionUser = Depends(require_api_user),
    db: Session = Depends(get_db),
    rid: str = Depends(get_request_id),
):
    """Start an Agent Mode run. It plans, then runs until a write needs approval,
    the agent asks a question, or it stops."""
    fenced = _mode_fence(request, need_agent=True)
    if fenced is not None:
        return fenced
    record = agent_run.start(db, user, body.goal, request_id=rid, mode=current_mode(), conversation_id=body.conversation_id)
    return _agent_view(record)


@router.get("/agent/runs/{run_id}")
def get_agent_run(
    request: Request,
    run_id: str,
    user: SessionUser = Depends(require_api_user),
    db: Session = Depends(get_db),
):
    fenced = _mode_fence(request, need_agent=True)
    if fenced is not None:
        return fenced
    record, missing = _agent_record(request, db, user, run_id)
    return missing or _agent_view(record)


@router.post("/agent/runs/{run_id}/approve")
def approve_agent(
    request: Request,
    run_id: str,
    body: AgentDecisionBody | None = None,
    user: SessionUser = Depends(require_api_user),
    db: Session = Depends(get_db),
):
    """Approve (or decline, with approved=false) the write step the run is waiting on."""
    fenced = _mode_fence(request, need_agent=True)
    if fenced is not None:
        return fenced
    record, missing = _agent_record(request, db, user, run_id)
    if missing is not None:
        return missing
    body = body or AgentDecisionBody()
    return _agent_view(agent_run.approve(db, user, record, approved=body.approved, note=body.note or ""))


@router.post("/agent/runs/{run_id}/reply")
def reply_agent(
    request: Request,
    run_id: str,
    body: AgentReplyBody,
    user: SessionUser = Depends(require_api_user),
    db: Session = Depends(get_db),
):
    """Answer the agent's clarification question."""
    fenced = _mode_fence(request, need_agent=True)
    if fenced is not None:
        return fenced
    record, missing = _agent_record(request, db, user, run_id)
    if missing is not None:
        return missing
    return _agent_view(agent_run.reply(db, user, record, body.text))


@router.post("/agent/runs/{run_id}/stop")
def stop_agent(
    request: Request,
    run_id: str,
    user: SessionUser = Depends(require_api_user),
    db: Session = Depends(get_db),
):
    fenced = _mode_fence(request, need_agent=True)
    if fenced is not None:
        return fenced
    record, missing = _agent_record(request, db, user, run_id)
    if missing is not None:
        return missing
    return _agent_view(agent_run.stop(db, user, record))


class MultiStartBody(BaseModel):
    goal: str = Field(min_length=1)
    pattern: str = "sequential"


@router.post("/multi/runs", status_code=201)
def start_multi(
    request: Request,
    body: MultiStartBody,
    user: SessionUser = Depends(require_api_user),
    db: Session = Depends(get_db),
    rid: str = Depends(get_request_id),
):
    """Run the supervisor and specialist AI agents in one coordination pattern
    (sequential, hierarchical, parallel, debate, market)."""
    fenced = _mode_fence(request, need_multi=True)
    if fenced is not None:
        return fenced
    record = multi.start(db, user, body.goal, pattern=body.pattern, request_id=rid, mode=current_mode())
    return {"run_id": record.run_id, "request_id": record.request_id, **record.payload}


@router.get("/multi/runs/{run_id}")
def get_multi_run(
    request: Request,
    run_id: str,
    user: SessionUser = Depends(require_api_user),
    db: Session = Depends(get_db),
):
    fenced = _mode_fence(request, need_multi=True)
    if fenced is not None:
        return fenced
    record = pipeline.visible_run(db, user, run_id)
    if record is None or record.kind != "multi":
        return error_response(request, code="NOT_FOUND", message=f"Multi-agent run {run_id.upper()} was not found.", status_code=404)
    return {"run_id": record.run_id, "request_id": record.request_id, **record.payload}
