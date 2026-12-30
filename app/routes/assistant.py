"""Assistant screens: RAG conversation, run record, agent run (screens 14–16)."""

from __future__ import annotations

import re
from types import SimpleNamespace

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse
from starlette.concurrency import run_in_threadpool
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.assistant.modes import (
    agent_allowed,
    assistant_allowed,
    current_mode,
    multi_agent_allowed,
)
from app.auth import SessionUser, csrf_valid, require_user
from app.db import get_db
from app.genai import exercises as exercise_registry
from app.genai import ho65, multi, pipeline, repeat_runner, workspace
from app.genai.agent import run as agent_run
from app.genai.prompt_builder import ABSTAIN
from app.models import Conversation, ConversationTurn, RunRecord, User
from app.services.errors import ServiceError
from app.templating import render, url_for_path

router = APIRouter(include_in_schema=False)

STALE_FORM = "That form expired. Please try again."
MISSING_EVIDENCE = ABSTAIN
_CITATION = re.compile(r"\[(P\d{2})\]")


def _redirect(path: str, status_code: int = 303) -> RedirectResponse:
    return RedirectResponse(url_for_path(path), status_code=status_code)


def _fence(request: Request, user: SessionUser, *, heading: str, message: str):
    return render(
        request,
        "assistant_fence.html",
        user=user,
        active_nav="assistant",
        heading=heading,
        message=message,
        status_code=403,
    )


def answer_html(text: str) -> str:
    from markupsafe import escape

    def replace(match: re.Match[str]) -> str:
        policy = match.group(1)
        return f'<a class="assistant-cite" href="#evidence-{policy}" data-testid="cite-{policy}">[{policy}]</a>'

    return _CITATION.sub(replace, str(escape(text)))


def _thread(db: Session, conversation_id: str | None) -> list[SimpleNamespace]:
    if not conversation_id:
        return []
    turns = pipeline.conversation_turns(db, conversation_id)
    runs = {t.run_id for t in turns if t.run_id}
    records = {r.run_id: r for r in db.query(RunRecord).filter(RunRecord.run_id.in_(runs))} if runs else {}
    out = []
    for turn in turns:
        payload = (records.get(turn.run_id).payload if turn.run_id in records else None) or {}
        parsed = payload.get("policy_answer") or {}
        out.append(
            SimpleNamespace(
                role=turn.role,
                content=turn.content,
                html=answer_html(turn.content) if turn.role == "assistant" else turn.content,
                run_id=turn.run_id,
                status=payload.get("status"),
                kind=payload.get("answer_kind"),
                confidence=parsed.get("confidence"),
                escalation=parsed.get("requires_escalation"),
                validation=(payload.get("validation") or {}).get("verdict"),
            )
        )
    return out


def _recent_conversations(db: Session, user: SessionUser, limit: int = 30) -> list[SimpleNamespace]:
    """The user's conversations for the Assistant side list, most recently active first.

    Ordered by the newest turn in each conversation (added or continued), not by when the
    conversation started. Turn ids only grow, so the order holds even when the business
    clock is fixed and every turn has the same timestamp.
    """
    last_turn = func.max(ConversationTurn.id).label("last_turn")
    ranked = db.execute(
        select(Conversation.conversation_id, last_turn)
        .join(ConversationTurn, ConversationTurn.conversation_id == Conversation.conversation_id)
        .where(Conversation.user_id == user.user_id)
        .group_by(Conversation.conversation_id)
        .order_by(last_turn.desc())
        .limit(limit)
    ).all()
    out: list[SimpleNamespace] = []
    for conversation_id, _last in ranked:
        conv = db.get(Conversation, conversation_id)
        turns = db.execute(
            select(ConversationTurn)
            .where(ConversationTurn.conversation_id == conv.conversation_id)
            .order_by(ConversationTurn.turn_no)
        ).scalars().all()
        asked = [t for t in turns if t.role == "agent"]
        if not asked:
            continue
        last_run = next((t.run_id for t in reversed(turns) if t.run_id), None)
        record = db.get(RunRecord, last_run) if last_run else None
        exercise_id = ((record.payload or {}).get("workspace") or {}).get("exercise_id") if record else None
        found = exercise_registry.get(exercise_id)
        exercise = found.label if found else exercise_id
        out.append(
            SimpleNamespace(
                conversation_id=conv.conversation_id,
                first=asked[0].content,
                questions=len(asked),
                created_at=conv.created_at,
                # Last activity: when the newest turn was added.
                updated_at=turns[-1].created_at,
                exercise=exercise,
            )
        )
    return out


def _last_budget(db: Session, thread: list[SimpleNamespace]) -> dict | None:
    """Token budget figures of the conversation's latest run, for the budget meter."""
    last = next((t.run_id for t in reversed(thread) if t.run_id), None)
    record = db.get(RunRecord, last) if last else None
    budget = ((record.payload or {}).get("budget") or {}) if record else {}
    if not budget:
        return None
    return {
        "run_id": last,
        "before": budget.get("total_before"),
        "after": budget.get("total_after"),
        "budget": budget.get("budget_tokens"),
    }


def _render_assistant(request, user, db, *, conversation_id=None, result=None, error=None, feedback=None, status_code=200):
    thread = _thread(db, conversation_id)
    return render(
        request,
        "assistant.html",
        user=user,
        active_nav="assistant",
        conversation_id=conversation_id,
        thread=thread,
        last_budget=_last_budget(db, thread),
        asked=sum(1 for t in thread if t.role == "agent"),
        recent=_recent_conversations(db, user),
        result=result,
        error=error,
        feedback=feedback,
        missing_evidence=MISSING_EVIDENCE,
        ctx=workspace.build_context(db, user),
        agent_mode=agent_allowed(),
        multi_agent_mode=multi_agent_allowed(),
        status_code=status_code,
    )


@router.get("/assistant")
def assistant_home(
    request: Request,
    conversation: str | None = None,
    user: SessionUser = Depends(require_user),
    db: Session = Depends(get_db),
):
    if not assistant_allowed():
        return _fence(
            request,
            user,
            heading="Assistant not available",
            message=(
                "The policy assistant is available in rag, agent, and multi_agent modes. "
                f"Current mode is {current_mode()}."
            ),
        )
    conversation_id = None
    if conversation:
        try:
            conversation_id = pipeline.open_conversation(db, user, conversation, current_mode()).conversation_id
        except ServiceError:
            conversation_id = None
    return _render_assistant(request, user, db, conversation_id=conversation_id)


@router.post("/assistant/ask")
async def assistant_ask(
    request: Request,
    user: SessionUser = Depends(require_user),
    db: Session = Depends(get_db),
):
    if not assistant_allowed():
        return _redirect("/dashboard")

    form = await request.form()
    question = str(form.get("question") or "").strip()
    conversation_id = str(form.get("conversation_id") or "").strip() or None
    if not csrf_valid(request, form.get("csrf_token")):
        return _render_assistant(
            request, user, db, conversation_id=conversation_id,
            error={"code": "CSRF_INVALID", "message": STALE_FORM}, status_code=400,
        )
    try:
        # Model calls take seconds: run them off the event loop so other users are not blocked.
        result = await run_in_threadpool(
            pipeline.ask,
            db,
            user,
            question,
            request_id=getattr(request.state, "request_id", "-"),
            mode=current_mode(),
            conversation_id=conversation_id,
        )
    except ServiceError as exc:
        db.rollback()
        return _render_assistant(
            request, user, db, conversation_id=conversation_id,
            error={"code": exc.code, "message": exc.message}, status_code=exc.status_code,
        )
    return _render_assistant(request, user, db, conversation_id=result["conversation_id"], result=result)


@router.post("/assistant/feedback")
async def assistant_feedback(
    request: Request,
    user: SessionUser = Depends(require_user),
    db: Session = Depends(get_db),
):
    if not assistant_allowed():
        return _redirect("/dashboard")
    form = await request.form()
    if not csrf_valid(request, form.get("csrf_token")):
        return _redirect("/assistant")
    useful = str(form.get("useful") or "").strip().lower()
    run_id = str(form.get("run_id") or "").strip()
    conversation_id = str(form.get("conversation_id") or "").strip() or None
    record = pipeline.visible_run(db, user, run_id) if run_id else None
    if record is not None:
        payload = dict(record.payload)
        payload["feedback"] = {"useful": useful == "yes", "request_id": record.request_id, "by": user.user_id}
        record.payload = payload
        db.commit()
    label = "Thanks — recorded as useful." if useful == "yes" else "Thanks — recorded as not useful."
    return _render_assistant(request, user, db, conversation_id=conversation_id, feedback=label)


@router.get("/assistant/runs/{run_id}")
def run_record_page(
    request: Request,
    run_id: str,
    user: SessionUser = Depends(require_user),
    db: Session = Depends(get_db),
):
    if not assistant_allowed():
        return _fence(
            request,
            user,
            heading="Run records not available",
            message=f"Run records require rag, agent or multi_agent mode. Current mode is {current_mode()}.",
        )
    record = pipeline.visible_run(db, user, run_id)
    if record is None:
        return render(
            request,
            "not_found.html",
            user=user,
            active_nav="assistant",
            heading="Run not found",
            message=f"No run record {run_id.upper()} is available.",
            back_label="Back to assistant",
            back_href=url_for_path("/assistant"),
            status_code=404,
        )
    payload = record.payload or {}
    if record.kind == "agent" or "steps" in payload:
        return _redirect(f"/assistant/agent/{record.run_id}")
    if record.kind == "sweep":
        return _redirect(f"/lab/sweeps/{record.run_id}")
    if record.kind == "repeat":
        return _redirect(f"/lab/repeat/{record.run_id}")
    if record.kind == repeat_runner.JOB_KIND:
        return _redirect(f"/lab/exercises/{payload.get('exercise_id')}?job={record.run_id}")
    owner = db.get(User, record.user_id) if record.user_id else None
    return render(
        request,
        "run_record.html",
        user=user,
        active_nav="assistant",
        record=record,
        p=payload,
        login=owner.username if owner else None,
        pinned=ho65.pinned_rows_for_run(db, record) if payload.get("workspace") else None,
    )


def _agent_fence(request: Request, user: SessionUser):
    return _fence(
        request,
        user,
        heading="Agent Mode not available",
        message=f"Agent Mode runs in agent or multi_agent mode only; never in rag or conventional. Current mode is {current_mode()}.",
    )


def _fixtures_for(user: SessionUser) -> list[dict]:
    from app.genai import fixtures

    n = fixtures.participant_number(user.username)
    if n is None:
        return []
    ids = fixtures.ids_for(n)
    return [
        {"transfer_id": tid, "label": v.label, "expected": v.expected, "customer_id": ids["customer_id"]}
        for v, tid in zip(fixtures.VARIANTS, ids["transfers"])
    ]


@router.get("/assistant/agent/new")
def agent_new_page(
    request: Request,
    conversation: str | None = None,
    user: SessionUser = Depends(require_user),
    db: Session = Depends(get_db),
):
    if not agent_allowed():
        return _agent_fence(request, user)
    return render(
        request,
        "agent_new.html",
        user=user,
        active_nav="assistant",
        ctx=workspace.build_context(db, user),
        fixtures=_fixtures_for(user),
        conversation_id=conversation,
        error=None,
    )


@router.post("/assistant/agent")
async def agent_start(
    request: Request,
    user: SessionUser = Depends(require_user),
    db: Session = Depends(get_db),
):
    if not agent_allowed():
        return _agent_fence(request, user)
    form = await request.form()
    if not csrf_valid(request, form.get("csrf_token")):
        return _redirect("/assistant/agent/new")
    goal = str(form.get("goal") or "")
    conversation_id = str(form.get("conversation_id") or "").strip() or None
    try:
        record = await run_in_threadpool(
            agent_run.start,
            db, user, goal, request_id=getattr(request.state, "request_id", "-"), mode=current_mode(), conversation_id=conversation_id
        )
    except ServiceError as exc:
        db.rollback()
        return render(
            request,
            "agent_new.html",
            user=user,
            active_nav="assistant",
            ctx=workspace.build_context(db, user),
            fixtures=_fixtures_for(user),
            conversation_id=conversation_id,
            error={"code": exc.code, "message": exc.message},
            status_code=exc.status_code,
        )
    return _redirect(f"/assistant/agent/{record.run_id}")


@router.get("/assistant/agent/{run_id}")
def agent_run_page(
    request: Request,
    run_id: str,
    user: SessionUser = Depends(require_user),
    db: Session = Depends(get_db),
):
    if not agent_allowed():
        return _agent_fence(request, user)
    record = agent_run.visible_agent_run(db, user, run_id)
    if record is None:
        return render(
            request,
            "not_found.html",
            user=user,
            active_nav="assistant",
            heading="Agent run not found",
            message=f"No agent run {run_id.upper()} is available.",
            back_label="Start an agent run",
            back_href=url_for_path("/assistant/agent/new"),
            status_code=404,
        )
    return render(request, "agent_run.html", user=user, active_nav="assistant", record=record, p=record.payload)


async def _agent_action(request: Request, user: SessionUser, db: Session, run_id: str, action):
    if not agent_allowed():
        return _agent_fence(request, user)
    form = await request.form()
    if not csrf_valid(request, form.get("csrf_token")):
        return _redirect(f"/assistant/agent/{run_id}")
    record = agent_run.visible_agent_run(db, user, run_id)
    if record is None:
        return _redirect("/assistant/agent/new")
    try:
        await run_in_threadpool(action, record, form)
    except ServiceError:
        db.rollback()
    return _redirect(f"/assistant/agent/{record.run_id}")


@router.post("/assistant/agent/{run_id}/approve")
async def agent_approve(request: Request, run_id: str, user: SessionUser = Depends(require_user), db: Session = Depends(get_db)):
    return await _agent_action(
        request, user, db, run_id,
        lambda record, form: agent_run.approve(db, user, record, approved=form.get("decision") == "approve", note=str(form.get("note") or "")),
    )


@router.post("/assistant/agent/{run_id}/reply")
async def agent_reply(request: Request, run_id: str, user: SessionUser = Depends(require_user), db: Session = Depends(get_db)):
    return await _agent_action(request, user, db, run_id, lambda record, form: agent_run.reply(db, user, record, str(form.get("text") or "")))


@router.post("/assistant/agent/{run_id}/stop")
async def agent_stop(request: Request, run_id: str, user: SessionUser = Depends(require_user), db: Session = Depends(get_db)):
    return await _agent_action(request, user, db, run_id, lambda record, form: agent_run.stop(db, user, record))


def _multi_fence(request: Request, user: SessionUser):
    return _fence(
        request,
        user,
        heading="Multi-agent runs not available",
        message=f"Available in multi_agent mode only; never loaded in rag, agent, or conventional mode. Current mode is {current_mode()}.",
    )


DEFAULT_MULTI_GOAL = "A customer sent €5,000 internationally yesterday ({transfer}). It shows settled. Can it still be cancelled? If not, raise recovery if eligible."


@router.get("/assistant/multi/new")
def multi_new_page(request: Request, user: SessionUser = Depends(require_user), db: Session = Depends(get_db)):
    if not multi_agent_allowed():
        return _multi_fence(request, user)
    fixtures = _fixtures_for(user)
    transfer = fixtures[0]["transfer_id"] if fixtures else "TRF-000060"
    return render(
        request,
        "multi_new.html",
        user=user,
        active_nav="assistant",
        ctx=workspace.build_context(db, user),
        patterns=multi.PATTERNS,
        goal=DEFAULT_MULTI_GOAL.format(transfer=transfer),
        error=None,
    )


@router.post("/assistant/multi")
async def multi_start(request: Request, user: SessionUser = Depends(require_user), db: Session = Depends(get_db)):
    if not multi_agent_allowed():
        return _multi_fence(request, user)
    form = await request.form()
    if not csrf_valid(request, form.get("csrf_token")):
        return _redirect("/assistant/multi/new")
    try:
        record = await run_in_threadpool(
            multi.start,
            db, user, str(form.get("goal") or ""), pattern=str(form.get("pattern") or "sequential"),
            request_id=getattr(request.state, "request_id", "-"), mode=current_mode(),
        )
    except ServiceError as exc:
        db.rollback()
        return render(
            request, "multi_new.html", user=user, active_nav="assistant", ctx=workspace.build_context(db, user),
            patterns=multi.PATTERNS, goal=str(form.get("goal") or ""), error={"code": exc.code, "message": exc.message},
            status_code=exc.status_code,
        )
    return _redirect(f"/assistant/multi/{record.run_id}")


@router.get("/assistant/multi/{run_id}")
def multi_agent_run_page(request: Request, run_id: str, user: SessionUser = Depends(require_user), db: Session = Depends(get_db)):
    if not multi_agent_allowed():
        return _multi_fence(request, user)
    if run_id.lower() in {"new", "start"}:
        return _redirect("/assistant/multi/new")
    record = pipeline.visible_run(db, user, run_id)
    if record is None or record.kind != "multi":
        return render(
            request,
            "not_found.html",
            user=user,
            active_nav="assistant",
            heading="Multi-agent run not found",
            message=f"No multi-agent run {run_id.upper()} is available.",
            back_label="Start a multi-agent run",
            back_href=url_for_path("/assistant/multi/new"),
            status_code=404,
        )
    return render(request, "multi_agent.html", user=user, active_nav="assistant", record=record, p=record.payload)
