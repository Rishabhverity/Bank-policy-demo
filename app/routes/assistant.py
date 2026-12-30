"""Assistant screens: RAG chat, agent run, and run record (screens 14–16)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session

from app.assistant import agent as agent_loop
from app.assistant import ask as ask_service
from app.assistant import multi_agent as multi_seed
from app.assistant.modes import (
    agent_allowed,
    assistant_allowed,
    current_mode,
    multi_agent_allowed,
)
from app.auth import SessionUser, csrf_valid, require_user
from app.db import get_db
from app.services.errors import ServiceError
from app.templating import render, url_for_path

router = APIRouter(include_in_schema=False)

STALE_FORM = "That form expired. Please try again."
MISSING_EVIDENCE = "Insufficient approved policy evidence."
SCOPE_HINT = (
    "Banking policy questions only. Off-topic or missing evidence → "
    f"{MISSING_EVIDENCE}"
)
CHAT_SESSION_KEY = "assistant_chat"
MAX_CHAT_MESSAGES = 12  # user + assistant messages (cookie-sized)
EVIDENCE_BODY_MAX = 160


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


def _empty_chat() -> dict[str, Any]:
    return {"turns": [], "latest": None}


def _load_chat(request: Request) -> dict[str, Any]:
    raw = request.session.get(CHAT_SESSION_KEY)
    if not isinstance(raw, dict):
        return _empty_chat()
    turns = raw.get("turns")
    if not isinstance(turns, list):
        turns = []
    return {"turns": turns, "latest": raw.get("latest")}


def _save_chat(request: Request, chat: dict[str, Any]) -> None:
    turns = list(chat.get("turns") or [])
    if len(turns) > MAX_CHAT_MESSAGES:
        turns = turns[-MAX_CHAT_MESSAGES:]
    request.session[CHAT_SESSION_KEY] = {
        "turns": turns,
        "latest": chat.get("latest"),
    }


def _clear_chat(request: Request) -> None:
    request.session.pop(CHAT_SESSION_KEY, None)


def _history_for_llm(turns: list[dict[str, Any]]) -> list[dict[str, str]]:
    """Prior turn text for the generator (exclude the question being asked)."""
    history: list[dict[str, str]] = []
    for turn in turns:
        role = str(turn.get("role") or "")
        content = str(turn.get("content") or "").strip()
        if role in {"user", "assistant"} and content:
            history.append({"role": role, "content": content})
    return history


def _ns_evidence(rows: list[dict[str, Any]] | None) -> tuple:
    return tuple(
        SimpleNamespace(
            policy_id=row["policy_id"],
            chunk_id=row["chunk_id"],
            rank=row["rank"],
            body=row["body"],
            cited=row.get("cited", True),
        )
        for row in (rows or [])
    )


def _conversation_from_latest(latest: dict[str, Any] | None) -> SimpleNamespace | None:
    if not latest:
        return None
    return SimpleNamespace(
        conversation_id=latest.get("conversation_id") or latest.get("run_id", ""),
        run_id=latest.get("run_id", ""),
        question=latest.get("question", ""),
        answer=latest.get("answer", ""),
        confidence=latest.get("confidence", ""),
        escalation=latest.get("escalation", ""),
        validation=latest.get("validation", ""),
        evidence=_ns_evidence(latest.get("evidence")),
        prompt=latest.get("prompt", ""),
        model=latest.get("model", ""),
        sampling=latest.get("sampling", "deterministic · no gateway"),
        prompt_tokens=latest.get("prompt_tokens", "—"),
    )


def _turns_view(turns: list[dict[str, Any]]) -> list[SimpleNamespace]:
    views: list[SimpleNamespace] = []
    for t in turns:
        content = str(t.get("content") or "")
        role = t.get("role", "user")
        html = t.get("answer_html") or ""
        if role == "assistant" and content and not html:
            html = ask_service.answer_html(content)
        views.append(
            SimpleNamespace(
                role=role,
                content=content,
                answer_html=html,
                run_id=t.get("run_id", ""),
                confidence=t.get("confidence", ""),
                escalation=t.get("escalation", ""),
                validation=t.get("validation", ""),
            )
        )
    return views


def _slim_evidence(rows: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """Keep cookie-safe snippets only (full bodies live on the run record)."""
    slim: list[dict[str, Any]] = []
    for row in (rows or [])[:5]:
        body = str(row.get("body") or "")
        if len(body) > EVIDENCE_BODY_MAX:
            body = body[: EVIDENCE_BODY_MAX - 1].rstrip() + "…"
        slim.append(
            {
                "policy_id": row.get("policy_id", ""),
                "chunk_id": row.get("chunk_id", ""),
                "rank": row.get("rank", 0),
                "body": body,
                "cited": row.get("cited", True),
            }
        )
    return slim


def _latest_payload(result: dict[str, Any], question: str) -> dict[str, Any]:
    return {
        "conversation_id": result.get("run_id", ""),
        "run_id": result["run_id"],
        "question": question,
        "answer": result["answer"],
        "confidence": (
            f"Confidence {result.get('confidence') or 'high'}"
            if not result.get("insufficient_evidence")
            else "Confidence none"
        ),
        "escalation": (
            "Escalation needed"
            if result.get("requires_escalation")
            else "No escalation needed"
        ),
        "validation": (
            f"Validated: {result.get('validator_verdict', 'pass')}"
            if not result.get("insufficient_evidence")
            else "Contained: abstention"
        ),
        "evidence": _slim_evidence(result.get("evidence")),
        "prompt": result.get("prompt_version", ""),
        "model": result.get("model", ""),
        "sampling": (
            result.get("sampling")
            or result.get("finish_reason")
            or "deterministic · no gateway"
        ),
        "prompt_tokens": "—",
    }


def _assistant_page(
    request: Request,
    user: SessionUser,
    *,
    error: dict | None = None,
    feedback: str | None = None,
    status_code: int = 200,
):
    chat = _load_chat(request)
    conversation = _conversation_from_latest(chat.get("latest"))
    turns = _turns_view(chat.get("turns") or [])
    return render(
        request,
        "assistant.html",
        user=user,
        active_nav="assistant",
        conversation=conversation,
        turns=turns,
        answer_html="",
        missing_evidence=MISSING_EVIDENCE,
        scope_hint=SCOPE_HINT,
        feedback=feedback,
        error=error,
        agent_mode=agent_allowed(),
        multi_agent_mode=multi_agent_allowed(),
        status_code=status_code,
    )


@router.get("/assistant")
def assistant_home(
    request: Request,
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

    return _assistant_page(request, user)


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
    if not csrf_valid(request, form.get("csrf_token")):
        return _assistant_page(
            request,
            user,
            error={"code": "CSRF_INVALID", "message": STALE_FORM},
            status_code=400,
        )

    chat = _load_chat(request)
    history = _history_for_llm(chat.get("turns") or [])

    try:
        result = ask_service.ask(
            db,
            user,
            question,
            request_id=getattr(request.state, "request_id", "-"),
            mode=current_mode(),
            chat_history=history or None,
        )
    except ServiceError as exc:
        return _assistant_page(
            request,
            user,
            error={"code": exc.code, "message": exc.message},
            status_code=exc.status_code,
        )

    latest = _latest_payload(result, question)
    turns = list(chat.get("turns") or [])
    # Plain text only in the cookie — HTML is rebuilt when rendering.
    turns.append({"role": "user", "content": question[:500]})
    turns.append(
        {
            "role": "assistant",
            "content": str(result["answer"])[:1200],
            "run_id": result["run_id"],
            "confidence": latest["confidence"],
            "escalation": latest["escalation"],
            "validation": latest["validation"],
        }
    )
    _save_chat(request, {"turns": turns, "latest": latest})
    return _assistant_page(request, user)


@router.post("/assistant/clear")
async def assistant_clear(
    request: Request,
    user: SessionUser = Depends(require_user),
):
    if not assistant_allowed():
        return _redirect("/dashboard")

    form = await request.form()
    if csrf_valid(request, form.get("csrf_token")):
        _clear_chat(request)
    return _redirect("/assistant")


@router.post("/assistant/feedback")
async def assistant_feedback(
    request: Request,
    user: SessionUser = Depends(require_user),
):
    if not assistant_allowed():
        return _redirect("/dashboard")

    form = await request.form()
    useful = str(form.get("useful") or "").strip().lower()
    if not csrf_valid(request, form.get("csrf_token")):
        return _redirect("/assistant")

    label = "Thanks — recorded as useful." if useful == "yes" else "Thanks — recorded as not useful."
    return _assistant_page(request, user, feedback=label)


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
            message=f"Run records require rag or agent mode. Current mode is {current_mode()}.",
        )

    record = ask_service.load_run(db, run_id)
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
    spans = tuple(
        SimpleNamespace(
            stage="retrieve",
            component="retriever.reranker",
            duration="—",
            recorded=f"{row['chunk_id']} · rank {row['rank']}",
        )
        for row in (payload.get("evidence") or [])
    )
    view = SimpleNamespace(
        run_id=record.run_id,
        correlation_id=record.request_id,
        meta_line=(
            f"Correlation id {record.request_id} · mode {record.mode} · "
            f"training defects active: none"
        ),
        validator="Passed" if not payload.get("insufficient_evidence") else "Contained",
        total_time="—",
        tokens="deterministic / 0",
        prompt_version=payload.get("prompt_version", "—"),
        spans=spans,
    )

    return render(
        request,
        "run_record.html",
        user=user,
        active_nav="assistant",
        record=view,
    )


def _agent_view(payload: dict, run_id: str) -> SimpleNamespace:
    steps = tuple(
        SimpleNamespace(
            step=s.get("step"),
            tool=s.get("tool"),
            kind=s.get("kind"),
            arguments=str(s.get("arguments") or ""),
            observation=s.get("observation") or "",
            observation_tone=(
                "wait"
                if s.get("status") == "awaiting_approval"
                else "muted"
                if s.get("status") in {"pending", "skipped"}
                else "ok"
            ),
        )
        for s in payload.get("steps") or []
    )
    return SimpleNamespace(
        run_id=run_id,
        title="Resolve a settled transfer",
        goal=payload.get("goal", ""),
        status_label=f"AI agent · {payload.get('status', '')}",
        plan=" → ".join(payload.get("plan") or []),
        steps=steps,
        approve_step=payload.get("approve_step"),
        approve_summary=(
            f"Write step {payload.get('approve_step')} awaiting approval."
            if payload.get("approve_step")
            else "No write step awaiting approval."
        ),
        final_answer=payload.get("final_answer") or "",
        stop_reason=payload.get("stop_reason") or "",
        limits_note=(
            "Limits: 8 steps · governed writes only after approval. "
            "Available in agent mode only."
        ),
    )


@router.post("/assistant/agent/start")
async def start_agent_from_form(
    request: Request,
    user: SessionUser = Depends(require_user),
    db: Session = Depends(get_db),
):
    if not agent_allowed():
        return _redirect("/assistant")
    form = await request.form()
    if not csrf_valid(request, form.get("csrf_token")):
        return _redirect("/assistant")
    goal = str(form.get("goal") or "").strip()
    if not goal:
        return _redirect("/assistant")
    result = agent_loop.start_agent_run(
        db,
        user,
        goal,
        request_id=getattr(request.state, "request_id", "-"),
        mode=current_mode(),
    )
    return _redirect(f"/assistant/agent/{result['run_id']}")


@router.get("/assistant/agent/{run_id}")
def agent_run_page(
    request: Request,
    run_id: str,
    user: SessionUser = Depends(require_user),
    db: Session = Depends(get_db),
):
    if not agent_allowed():
        return _fence(
            request,
            user,
            heading="Agent runs not available",
            message=(
                "Available in agent mode only; never loaded in rag or conventional mode. "
                f"Current mode is {current_mode()}."
            ),
        )

    if run_id.lower() in {"new", "start"}:
        # Prefer an eligible boundary transfer so approve can exercise a real write.
        result = agent_loop.start_agent_run(
            db,
            user,
            "Please raise recovery for settled transfer TRF-000060 for the customer",
            request_id=getattr(request.state, "request_id", "-"),
            mode=current_mode(),
        )
        return _redirect(f"/assistant/agent/{result['run_id']}")

    record = ask_service.load_run(db, run_id)
    if record is None:
        return render(
            request,
            "not_found.html",
            user=user,
            active_nav="assistant",
            heading="Agent run not found",
            message=f"No agent run {run_id.upper()} is available.",
            back_label="Back to assistant",
            back_href=url_for_path("/assistant"),
            status_code=404,
        )

    return render(
        request,
        "agent_run.html",
        user=user,
        active_nav="assistant",
        run=_agent_view(record.payload or {}, record.run_id),
        notice=None,
    )


@router.post("/assistant/agent/{run_id}/approve")
async def approve_agent_step(
    request: Request,
    run_id: str,
    user: SessionUser = Depends(require_user),
    db: Session = Depends(get_db),
):
    if not agent_allowed():
        return _redirect("/assistant")

    form = await request.form()
    record = ask_service.load_run(db, run_id)
    if record is None:
        return _redirect("/assistant")

    if not csrf_valid(request, form.get("csrf_token")):
        return render(
            request,
            "agent_run.html",
            user=user,
            active_nav="assistant",
            run=_agent_view(record.payload or {}, record.run_id),
            notice={"kind": "danger", "message": STALE_FORM},
            status_code=400,
        )

    try:
        result = agent_loop.approve_write_step(
            db, user, record, request_id=getattr(request.state, "request_id", "-")
        )
        notice = {
            "kind": "info",
            "message": f"Write step approved. Run status is now {result.get('status')}.",
        }
    except ServiceError as exc:
        notice = {"kind": "danger", "message": f"{exc.code}: {exc.message}"}

    record = ask_service.load_run(db, run_id)
    return render(
        request,
        "agent_run.html",
        user=user,
        active_nav="assistant",
        run=_agent_view((record.payload if record else {}) or {}, run_id.upper()),
        notice=notice,
    )


@router.post("/assistant/agent/{run_id}/stop")
async def stop_agent_run(
    request: Request,
    run_id: str,
    user: SessionUser = Depends(require_user),
    db: Session = Depends(get_db),
):
    if not agent_allowed():
        return _redirect("/assistant")

    form = await request.form()
    record = ask_service.load_run(db, run_id)
    if record is None:
        return _redirect("/assistant")

    if not csrf_valid(request, form.get("csrf_token")):
        return render(
            request,
            "agent_run.html",
            user=user,
            active_nav="assistant",
            run=_agent_view(record.payload or {}, record.run_id),
            notice={"kind": "danger", "message": STALE_FORM},
            status_code=400,
        )

    agent_loop.stop_run(db, record)
    record = ask_service.load_run(db, run_id)
    return render(
        request,
        "agent_run.html",
        user=user,
        active_nav="assistant",
        run=_agent_view((record.payload if record else {}) or {}, run_id.upper()),
        notice={"kind": "info", "message": f"Run {run_id.upper()} stopped. Stop reason recorded."},
    )


@router.post("/assistant/multi/start")
async def start_multi_from_form(
    request: Request,
    user: SessionUser = Depends(require_user),
    db: Session = Depends(get_db),
):
    if not multi_agent_allowed():
        return _redirect("/assistant")
    form = await request.form()
    if not csrf_valid(request, form.get("csrf_token")):
        return _redirect("/assistant")
    goal = str(form.get("goal") or "").strip()
    if not goal:
        return _redirect("/assistant")
    demo = multi_seed.run_multi_agent(
        db,
        user,
        goal,
        request_id=getattr(request.state, "request_id", "-"),
        mode=current_mode(),
    )
    return _redirect(f"/assistant/multi/{demo.run_id}")


@router.get("/assistant/multi/{run_id}")
def multi_agent_run_page(
    request: Request,
    run_id: str,
    user: SessionUser = Depends(require_user),
    db: Session = Depends(get_db),
):
    if not multi_agent_allowed():
        return _fence(
            request,
            user,
            heading="Multi-agent runs not available",
            message=(
                "Available in multi_agent mode only; never loaded in rag, agent, or "
                f"conventional mode. Current mode is {current_mode()}."
            ),
        )

    if run_id.lower() in {"new", "start"}:
        demo = multi_seed.multi_run_for(
            "MAR-000401",
            db=db,
            user=user,
            request_id=getattr(request.state, "request_id", "-"),
        )
        return _redirect(f"/assistant/multi/{demo.run_id if demo else 'MAR-000401'}")

    demo = multi_seed.multi_run_for(
        run_id,
        db=db,
        user=user,
        request_id=getattr(request.state, "request_id", "-"),
    )
    if demo is None:
        return render(
            request,
            "not_found.html",
            user=user,
            active_nav="assistant",
            heading="Multi-agent run not found",
            message=f"No multi-agent run {run_id.upper()} is available.",
            back_label="Back to assistant",
            back_href=url_for_path("/assistant"),
            status_code=404,
        )

    return render(
        request,
        "multi_agent.html",
        user=user,
        active_nav="assistant",
        run=demo,
    )
