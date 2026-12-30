"""Assistant API: ask, run records, agent plan/approve (mode-fenced)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.deps import get_request_id, require_api_user
from app.api.errors import error_response
from app.assistant import agent as agent_loop
from app.assistant import ask as ask_service
from app.assistant import multi_agent as multi_seed
from app.assistant.modes import (
    agent_allowed,
    assistant_allowed,
    current_mode,
    multi_agent_allowed,
)
from app.auth import SessionUser
from app.db import get_db

router = APIRouter(tags=["assistant"], prefix="/assistant")


class AskBody(BaseModel):
    question: str = Field(min_length=1)


class AgentStartBody(BaseModel):
    goal: str = Field(min_length=1)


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


@router.post("/ask", status_code=201)
def ask(
    request: Request,
    body: AskBody,
    user: SessionUser = Depends(require_api_user),
    db: Session = Depends(get_db),
    rid: str = Depends(get_request_id),
):
    fenced = _mode_fence(request)
    if fenced is not None:
        return fenced
    return ask_service.ask(db, user, body.question, request_id=rid, mode=current_mode())


@router.get("/runs/{run_id}")
def get_run(
    request: Request,
    run_id: str,
    user: SessionUser = Depends(require_api_user),
    db: Session = Depends(get_db),
):
    fenced = _mode_fence(request)
    if fenced is not None:
        return fenced
    record = ask_service.load_run(db, run_id)
    if record is None:
        return error_response(
            request, code="NOT_FOUND", message=f"Run {run_id.upper()} was not found.", status_code=404
        )
    return {
        "run_id": record.run_id,
        "request_id": record.request_id,
        "mode": record.mode,
        "created_at": record.created_at.isoformat() if record.created_at else None,
        "payload": record.payload,
    }


@router.post("/agent/runs", status_code=201)
def start_agent(
    request: Request,
    body: AgentStartBody,
    user: SessionUser = Depends(require_api_user),
    db: Session = Depends(get_db),
    rid: str = Depends(get_request_id),
):
    fenced = _mode_fence(request, need_agent=True)
    if fenced is not None:
        return fenced
    return agent_loop.start_agent_run(db, user, body.goal, request_id=rid, mode=current_mode())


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
    record = ask_service.load_run(db, run_id)
    if record is None or record.mode not in {"agent", "multi_agent"}:
        return error_response(
            request, code="NOT_FOUND", message=f"Agent run {run_id.upper()} was not found.", status_code=404
        )
    return {
        "run_id": record.run_id,
        "request_id": record.request_id,
        "mode": record.mode,
        "created_at": record.created_at.isoformat() if record.created_at else None,
        **(record.payload or {}),
    }


@router.post("/agent/runs/{run_id}/approve")
def approve_agent(
    request: Request,
    run_id: str,
    user: SessionUser = Depends(require_api_user),
    db: Session = Depends(get_db),
    rid: str = Depends(get_request_id),
):
    fenced = _mode_fence(request, need_agent=True)
    if fenced is not None:
        return fenced
    record = ask_service.load_run(db, run_id)
    if record is None:
        return error_response(
            request, code="NOT_FOUND", message=f"Agent run {run_id.upper()} was not found.", status_code=404
        )
    return agent_loop.approve_write_step(db, user, record, request_id=rid)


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
    record = ask_service.load_run(db, run_id)
    if record is None:
        return error_response(
            request, code="NOT_FOUND", message=f"Agent run {run_id.upper()} was not found.", status_code=404
        )
    return agent_loop.stop_run(db, record)


@router.get("/multi/runs/{run_id}")
def get_multi_run(
    request: Request,
    run_id: str,
    user: SessionUser = Depends(require_api_user),
    db: Session = Depends(get_db),
    rid: str = Depends(get_request_id),
):
    fenced = _mode_fence(request, need_multi=True)
    if fenced is not None:
        return fenced
    demo = multi_seed.multi_run_for(run_id, db=db, user=user, request_id=rid)
    if demo is None:
        return error_response(
            request,
            code="NOT_FOUND",
            message=f"Multi-agent run {run_id.upper()} was not found.",
            status_code=404,
        )
    return {
        "run_id": demo.run_id,
        "title": demo.title,
        "goal": demo.goal,
        "status_label": demo.status_label,
        "supervisor_note": demo.supervisor_note,
        "coordination": demo.coordination,
        "stop_rule": demo.stop_rule,
        "specialists": [
            {
                "role": s.role,
                "label": s.label,
                "status": s.status,
                "handoff": s.handoff,
                "detail": s.detail,
            }
            for s in demo.specialists
        ],
    }

@router.post("/multi/runs", status_code=201)
def start_multi_run(
    request: Request,
    body: AgentStartBody,
    user: SessionUser = Depends(require_api_user),
    db: Session = Depends(get_db),
    rid: str = Depends(get_request_id),
):
    fenced = _mode_fence(request, need_multi=True)
    if fenced is not None:
        return fenced
    demo = multi_seed.run_multi_agent(
        db, user, body.goal, request_id=rid, mode=current_mode()
    )
    return {
        "run_id": demo.run_id,
        "title": demo.title,
        "goal": demo.goal,
        "status_label": demo.status_label,
        "supervisor_note": demo.supervisor_note,
        "coordination": demo.coordination,
        "stop_rule": demo.stop_rule,
        "specialists": [
            {
                "role": s.role,
                "label": s.label,
                "status": s.status,
                "handoff": s.handoff,
                "detail": s.detail,
            }
            for s in demo.specialists
        ],
    }
