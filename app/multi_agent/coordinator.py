"""Multi-agent coordinator: Supervisor + specialists with hand-off caps."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import clock
from app.auth import SessionUser
from app.models import RunRecord
from app.multi_agent import supervisor as sup
from app.multi_agent.compliance_agent import run_compliance
from app.multi_agent.drafting_agent import run_drafting
from app.multi_agent.handoffs import validate_handoff
from app.multi_agent.recovery_agent import run_recovery
from app.multi_agent.retrieval_agent import run_retrieval
from app.multi_agent.roster import MAX_HANDOFFS, REMITS, ROSTER
from app.multi_agent.state import Blackboard
from app.multi_agent.views import MultiAgentRun, SpecialistAgent
from app.services.errors import ServiceError

DEFAULT_MULTI_GOAL = (
    "Customer asks whether the €5,000 settled transfer TRF-000101 can still be "
    "cancelled, and whether recovery is available."
)


def _next_run_id(db: Session, prefix: str = "MAR") -> str:
    """Next zero-padded id for this prefix only (ignore non-numeric smoke ids)."""
    rows = db.execute(
        select(RunRecord.run_id).where(RunRecord.run_id.like(f"{prefix}-%"))
    ).scalars().all()
    number = 0
    for rid in rows:
        suffix = str(rid).rsplit("-", 1)[-1]
        if suffix.isdigit():
            number = max(number, int(suffix))
    return f"{prefix}-{number + 1:06d}"


def _specialist_card(
    role: str,
    *,
    status: str,
    handoff: str,
    detail: str,
) -> SpecialistAgent:
    remit = REMITS[role]
    return SpecialistAgent(
        role=role,
        label=remit.label,
        status=status,
        handoff=handoff,
        detail=detail,
    )


def _build_view(
    board: Blackboard,
    specialists: dict[str, SpecialistAgent],
    *,
    stop_reason: str = "",
) -> MultiAgentRun:
    ordered = tuple(specialists[r] for r in ("retrieval", "drafting", "compliance", "recovery"))
    done_count = sum(1 for s in ordered if s.status == "done")
    active = next(
        (s.role for s in ordered if s.status in {"active", "blocked"}),
        "supervisor",
    )
    return MultiAgentRun(
        run_id=board.run_id,
        title="Supervised recovery answer",
        goal=board.goal,
        status_label=(
            f"Supervisor · hand-off {min(done_count, MAX_HANDOFFS)} of {MAX_HANDOFFS} · "
            f"{active} active"
        ),
        supervisor_note=(
            "Supervisor delegated retrieval → drafting → compliance"
            + (" → recovery." if sup.goal_needs_recovery(board.goal) else ".")
            + " Each specialist records a hand-off; the supervisor merges only after compliance."
        ),
        coordination="sequential_with_compliance_gate",
        specialists=ordered,
        stop_rule=(
            f"Stop when recovery returns a blocking reason or iteration cap ({MAX_HANDOFFS}) is hit."
        ),
        final_answer=board.final_answer,
        stop_reason=stop_reason,
    )


def run_multi_agent(
    db: Session,
    user: SessionUser,
    goal: str,
    *,
    request_id: str,
    mode: str = "multi_agent",
    commit: bool = True,
    run_id: str | None = None,
) -> MultiAgentRun:
    text = (goal or "").strip()
    if not text:
        raise ServiceError("GOAL_REQUIRED", "A goal is required.", status_code=422)

    rid = run_id or _next_run_id(db)
    board = Blackboard(run_id=rid, goal=text)
    specialists: dict[str, SpecialistAgent] = {
        role: _specialist_card(role, status="waiting", handoff="queued", detail="not started")
        for role in ("retrieval", "drafting", "compliance", "recovery")
    }
    stop_reason = "completed"
    handoff_payload: dict[str, Any] = {"goal": text}
    delegations: list[dict[str, Any]] = []

    # --- Supervisor bootstrap ---
    sup.bootstrap(board)

    def _delegate(producer: str, consumer: str, payload: dict[str, Any]) -> list[str]:
        errs = validate_handoff(producer, consumer, payload)
        board.record_handoff(producer=producer, consumer=consumer, payload=payload, errors=errs)
        delegations.append(
            {
                "from": producer,
                "to": consumer,
                "validation": errs,
                "accepted": not errs,
                "reason": f"{producer}→{consumer}",
            }
        )
        return errs

    # --- Retrieval ---
    if board.handoff_count >= MAX_HANDOFFS:
        stop_reason = "handoff_cap"
    else:
        errs = _delegate("supervisor", "retrieval", handoff_payload)
        if errs:
            stop_reason = "invalid_handoff"
            specialists["retrieval"] = _specialist_card(
                "retrieval", status="blocked", handoff="rejected", detail="; ".join(errs)
            )
        else:
            handoff_payload = run_retrieval(board, db, user)
            specialists["retrieval"] = _specialist_card(
                "retrieval",
                status="done",
                handoff="handed to drafting",
                detail=board.agent_traces[-1]["detail"],
            )

    # --- Drafting ---
    if stop_reason == "completed" and board.handoff_count < MAX_HANDOFFS:
        errs = _delegate("retrieval", "drafting", handoff_payload)
        if errs:
            stop_reason = "invalid_handoff"
            specialists["drafting"] = _specialist_card(
                "drafting", status="blocked", handoff="rejected", detail="; ".join(errs)
            )
        else:
            handoff_payload = run_drafting(board)
            if not board.agent_traces[-1].get("ok", True):
                stop_reason = "failed"
                specialists["drafting"] = _specialist_card(
                    "drafting",
                    status="blocked",
                    handoff="failed",
                    detail=board.agent_traces[-1]["detail"],
                )
            else:
                specialists["drafting"] = _specialist_card(
                    "drafting",
                    status="done",
                    handoff="handed to compliance",
                    detail=board.agent_traces[-1]["detail"],
                )

    # --- Compliance ---
    if stop_reason == "completed" and board.handoff_count < MAX_HANDOFFS:
        errs = _delegate("drafting", "compliance", handoff_payload)
        if errs:
            stop_reason = "invalid_handoff"
            specialists["compliance"] = _specialist_card(
                "compliance", status="blocked", handoff="rejected", detail="; ".join(errs)
            )
        else:
            handoff_payload = run_compliance(board)
            if board.compliance_pass:
                next_agent = sup.next_after_compliance(board)
                handoff_label = (
                    "handed to recovery" if next_agent == "recovery" else "returned to supervisor"
                )
                specialists["compliance"] = _specialist_card(
                    "compliance",
                    status="done",
                    handoff=handoff_label,
                    detail=board.agent_traces[-1]["detail"],
                )
                if next_agent == "stop" and sup.goal_needs_recovery(board.goal) and not board.transfer_id:
                    stop_reason = "missing_transfer"
                    specialists["recovery"] = _specialist_card(
                        "recovery",
                        status="blocked",
                        handoff="rejected",
                        detail="A transfer id (TRF-…) is required before recovery can be checked.",
                    )
                elif next_agent == "stop":
                    # Policy-only: skip recovery
                    specialists["recovery"] = _specialist_card(
                        "recovery",
                        status="skipped",
                        handoff="not required",
                        detail="Goal did not require recovery specialist",
                    )
                    stop_reason = "completed"
            else:
                stop_reason = "compliance_failed"
                specialists["compliance"] = _specialist_card(
                    "compliance",
                    status="blocked",
                    handoff="blocked",
                    detail=board.agent_traces[-1]["detail"],
                )
                specialists["recovery"] = _specialist_card(
                    "recovery",
                    status="waiting",
                    handoff="not started",
                    detail="compliance gate closed",
                )

    # --- Recovery (only writer; only when needed) ---
    if (
        stop_reason == "completed"
        and board.compliance_pass
        and sup.goal_needs_recovery(board.goal)
        and board.handoff_count < MAX_HANDOFFS
    ):
        errs = _delegate("compliance", "recovery", handoff_payload)
        if errs:
            stop_reason = "invalid_handoff"
            specialists["recovery"] = _specialist_card(
                "recovery", status="blocked", handoff="rejected", detail="; ".join(errs)
            )
        else:
            handoff_payload = run_recovery(board, db, user, request_id=request_id)
            last = board.agent_traces[-1]
            if last.get("ok", True):
                specialists["recovery"] = _specialist_card(
                    "recovery",
                    status="done",
                    handoff="awaiting supervisor merge",
                    detail=last["detail"],
                )
                # Recovery → supervisor edge (merge)
                _delegate("recovery", "supervisor", handoff_payload)
            else:
                stop_reason = "eligibility_blocked"
                specialists["recovery"] = _specialist_card(
                    "recovery",
                    status="active",
                    handoff="awaiting supervisor merge",
                    detail=last["detail"],
                )
                _delegate("recovery", "supervisor", handoff_payload)
    elif (
        stop_reason == "completed"
        and board.compliance_pass
        and sup.goal_needs_recovery(board.goal)
        and board.handoff_count >= MAX_HANDOFFS
        and specialists["recovery"].status == "waiting"
    ):
        # Needed recovery but already at the hand-off cap.
        stop_reason = "handoff_cap"
        specialists["recovery"] = _specialist_card(
            "recovery",
            status="blocked",
            handoff="capped",
            detail=f"Hand-off cap ({MAX_HANDOFFS}) reached before recovery",
        )

    board.status = (
        "completed" if stop_reason in {"completed", "eligibility_blocked"} else stop_reason
    )
    note = ""
    if stop_reason == "missing_transfer":
        note = "A transfer id (TRF-…) is required before recovery can be checked."
    elif board.recovery_detail:
        note = board.recovery_detail
    board.final_answer = "\n\n".join(part for part in (board.draft_answer, note) if part)
    view = _build_view(board, specialists, stop_reason=stop_reason)

    payload: dict[str, Any] = {
        "goal": text,
        "title": view.title,
        "status_label": view.status_label,
        "supervisor_note": view.supervisor_note,
        "coordination": view.coordination,
        "stop_rule": view.stop_rule,
        "stop_reason": stop_reason,
        "final_answer": board.final_answer,
        "roster": list(ROSTER),
        "specialists": [
            {
                "role": s.role,
                "label": s.label,
                "status": s.status,
                "handoff": s.handoff,
                "detail": s.detail,
                "producing_agent": s.role,
            }
            for s in view.specialists
        ],
        "delegations": delegations,
        "handoffs": [
            {
                "handoff_id": h.handoff_id,
                "producer": h.producer,
                "consumer": h.consumer,
                "payload_keys": h.payload_keys,
                "ok": h.ok,
                "errors": h.errors,
            }
            for h in board.handoffs
        ],
        "agent_traces": board.agent_traces,
        "handoff_payload": {
            k: v for k, v in handoff_payload.items() if k != "chunks"
        },
        "evidence": board.chunks,
        "iteration_count": board.handoff_count,
        "max_handoffs": MAX_HANDOFFS,
        "principal": user.user_id,
        "created_at": clock.now().isoformat(),
        "transfer_id": board.transfer_id,
        "compliance_pass": board.compliance_pass,
        "write_performed": board.write_performed,
        "case_id": board.case_id,
    }

    existing = db.get(RunRecord, rid)
    if existing is None:
        db.add(
            RunRecord(
                run_id=rid,
                request_id=request_id,
                mode=mode,
                created_at=clock.now(),
                payload=payload,
            )
        )
    else:
        existing.payload = payload
        existing.request_id = request_id
        existing.mode = mode

    if commit:
        db.commit()

    return view


def multi_run_for(
    run_id: str = "MAR-000401",
    *,
    db: Session | None = None,
    user: SessionUser | None = None,
    request_id: str = "multi-demo",
) -> MultiAgentRun | None:
    key = run_id.upper().replace("_", "-")
    if key in {"NEW", "START"}:
        key = "MAR-000401"
    if not key.startswith("MAR-") and key != "MAR-000401":
        if db is not None:
            record = db.get(RunRecord, key)
            if record is None or record.mode != "multi_agent":
                return None
            return _view_from_payload(record.run_id, record.payload or {})
        return None

    if db is not None and user is not None:
        stored_id = "MAR-000401" if key in {"MAR-000401", "MAR000401"} else key
        record = db.get(RunRecord, stored_id)
        if record is not None and record.mode == "multi_agent":
            return _view_from_payload(record.run_id, record.payload or {})
        if stored_id == "MAR-000401":
            return run_multi_agent(
                db,
                user,
                DEFAULT_MULTI_GOAL,
                request_id=request_id,
                run_id="MAR-000401",
            )
        return None

    # Offline fallback for callers without a session (API fence tests before DB).
    return MultiAgentRun(
        run_id="MAR-000401",
        title="Supervised recovery answer",
        goal=DEFAULT_MULTI_GOAL,
        status_label="Supervisor · hand-off 3 of 4 · recovery active",
        supervisor_note=(
            "Supervisor delegated retrieval → drafting → compliance → recovery. "
            "Each specialist records a hand-off; the supervisor merges only after compliance."
        ),
        coordination="sequential_with_compliance_gate",
        specialists=(
            SpecialistAgent(
                role="retrieval",
                label="Retrieval AI agent",
                status="done",
                handoff="handed to drafting",
                detail="Top-k 3 · P02-v2.0-01, P03-v1.2-01, P04-v2.2-01",
            ),
            SpecialistAgent(
                role="drafting",
                label="Drafting AI agent",
                status="done",
                handoff="handed to compliance",
                detail="Draft cites [P02] and [P03]; marker REQ_POLICY_01 present",
            ),
            SpecialistAgent(
                role="compliance",
                label="Compliance AI agent",
                status="done",
                handoff="handed to recovery",
                detail="Citations ⊆ evidence · no free-text policy · verdict pass",
            ),
            SpecialistAgent(
                role="recovery",
                label="Recovery AI agent",
                status="active",
                handoff="awaiting supervisor merge",
                detail="check_recovery_eligibility on TRF-000101 · CASE_ALREADY_OPEN",
            ),
        ),
        stop_rule="Stop when recovery returns a blocking reason or iteration cap (4) is hit.",
    )


def _view_from_payload(run_id: str, payload: dict[str, Any]) -> MultiAgentRun:
    specs = tuple(
        SpecialistAgent(
            role=s["role"],
            label=s["label"],
            status=s["status"],
            handoff=s["handoff"],
            detail=s["detail"],
        )
        for s in payload.get("specialists") or []
    )
    return MultiAgentRun(
        run_id=run_id,
        title=payload.get("title", "Multi-agent run"),
        goal=payload.get("goal", ""),
        status_label=payload.get("status_label", ""),
        supervisor_note=payload.get("supervisor_note", ""),
        coordination=payload.get("coordination", ""),
        specialists=specs,
        stop_rule=payload.get("stop_rule", ""),
        final_answer=str(payload.get("final_answer") or payload.get("handoff_payload", {}).get("draft_answer") or ""),
        stop_reason=str(payload.get("stop_reason") or ""),
    )


def new_run_id() -> str:
    return f"MAR-{uuid4().hex[:6].upper()}"
