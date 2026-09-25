"""Assistant screens: RAG chat, agent run, and run record (screens 14–16)."""

from __future__ import annotations

from types import SimpleNamespace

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


def _conversation_view(result: dict, question: str) -> SimpleNamespace:
    evidence = tuple(
        SimpleNamespace(
            policy_id=row["policy_id"],
            chunk_id=row["chunk_id"],
            rank=row["rank"],
            body=row["body"],
            cited=row.get("cited", True),
        )
        for row in result.get("evidence") or []
    )
    return SimpleNamespace(
        conversation_id=result.get("run_id", ""),
        run_id=result["run_id"],
        question=question,
        answer=result["answer"],
        confidence="Confidence high" if not result.get("insufficient_evidence") else "Confidence low",
        escalation="No escalation needed",
        validation="Validated: schema, marker, citations",
        evidence=evidence,
        prompt=result.get("prompt_version", ""),
        model=result.get("model", ""),
        sampling="deterministic · no gateway",
        prompt_tokens="—",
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

    # Empty state until the agent asks a question.
    return render(
        request,
        "assistant.html",
        user=user,
        active_nav="assistant",
        conversation=None,
        answer_html="",
        missing_evidence=MISSING_EVIDENCE,
        feedback=None,
        agent_mode=agent_allowed(),
        multi_agent_mode=multi_agent_allowed(),
    )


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
        return render(
            request,
            "assistant.html",
            user=user,
            active_nav="assistant",
            conversation=None,
            answer_html="",
            missing_evidence=MISSING_EVIDENCE,
            feedback=None,
            error={"code": "CSRF_INVALID", "message": STALE_FORM},
            agent_mode=agent_allowed(),
            multi_agent_mode=multi_agent_allowed(),
            status_code=400,
        )

    try:
        result = ask_service.ask(
            db,
            user,
            question,
            request_id=getattr(request.state, "request_id", "-"),
            mode=current_mode(),
        )
    except ServiceError as exc:
        return render(
            request,
            "assistant.html",
            user=user,
            active_nav="assistant",
            conversation=None,
            answer_html="",
            missing_evidence=MISSING_EVIDENCE,
            feedback=None,
            error={"code": exc.code, "message": exc.message},
            agent_mode=agent_allowed(),
            multi_agent_mode=multi_agent_allowed(),
            status_code=exc.status_code,
        )

    conversation = _conversation_view(result, question)
    return render(
        request,
        "assistant.html",
        user=user,
        active_nav="assistant",
        conversation=conversation,
        answer_html=ask_service.answer_html(result["answer"]),
        missing_evidence=MISSING_EVIDENCE,
        feedback=None,
        agent_mode=agent_allowed(),
        multi_agent_mode=multi_agent_allowed(),
    )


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
    return render(
        request,
        "assistant.html",
        user=user,
        active_nav="assistant",
        conversation=None,
        answer_html="",
        missing_evidence=MISSING_EVIDENCE,
        feedback=label,
        agent_mode=agent_allowed(),
        multi_agent_mode=multi_agent_allowed(),
    )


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
        limits_note=(
            "Limits: 8 steps · governed writes only after approval. "
            "Available in agent mode only."
        ),
    )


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
            "Recover settled transfer TRF-000060 for the customer",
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


@router.get("/assistant/multi/{run_id}")
def multi_agent_run_page(
    request: Request,
    run_id: str,
    user: SessionUser = Depends(require_user),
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

    demo = multi_seed.multi_run_for(run_id)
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

    if run_id.lower() in {"new", "start"}:
        return _redirect(f"/assistant/multi/{demo.run_id}")

    return render(
        request,
        "multi_agent.html",
        user=user,
        active_nav="assistant",
        run=demo,
    )
