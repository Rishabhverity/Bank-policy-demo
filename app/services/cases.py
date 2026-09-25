"""Case workflow: approve, reject, transition, notes."""

from __future__ import annotations

from sqlalchemy.orm import Session

from app import audit, clock
from app.auth import SessionUser
from app.models import Case
from app.services.errors import ServiceError

FORBIDDEN_ROLE = "Only a team lead can approve or reject a case."
REJECT_NOTE_REQUIRED = "A decision note is required when rejecting a case."

RECOVERY_TRANSITIONS = {
    "Open": ("In progress", "Closed"),
    "In progress": ("Closed",),
    "Awaiting approval": (),
    "Rejected": (),
    "Closed": (),
}

FRAUD_TRANSITIONS = {
    "Open": ("Under review", "Closed"),
    "Under review": ("Closed",),
    "Closed": (),
}


def decide_case(
    db: Session,
    user: SessionUser,
    case: Case,
    *,
    approved: bool,
    note: str = "",
    request_id: str,
    commit: bool = True,
) -> Case:
    if not user.is_team_lead:
        raise ServiceError("FORBIDDEN_ROLE", FORBIDDEN_ROLE, status_code=403)
    if case.status != "Awaiting approval":
        raise ServiceError(
            "CASE_NOT_AWAITING_APPROVAL",
            f"Case {case.case_id} is {case.status}, so there is nothing to decide.",
            status_code=409,
        )
    if not approved and not (note or "").strip():
        raise ServiceError("DECISION_NOTE_REQUIRED", REJECT_NOTE_REQUIRED, status_code=422)

    now = clock.now()
    before = {"status": case.status, "approved_by": case.approved_by}
    case.status = "Open" if approved else "Rejected"
    case.approved_by = user.user_id
    case.decision_note = (note or "").strip() or None
    case.decided_at = now
    audit.write_entry(
        db,
        actor=user.username,
        action="case.approve" if approved else "case.reject",
        entity="case",
        entity_id=case.case_id,
        request_id_value=request_id,
        before=before,
        after={"status": case.status, "approved_by": user.user_id, "decision_note": case.decision_note},
    )
    if commit:
        db.commit()
    return case


def transition_case(
    db: Session,
    user: SessionUser,
    case: Case,
    *,
    status: str,
    request_id: str,
    commit: bool = True,
) -> Case:
    table = RECOVERY_TRANSITIONS if case.type == "recovery" else FRAUD_TRANSITIONS
    allowed = table.get(case.status, ())
    if status not in allowed:
        raise ServiceError(
            "INVALID_TRANSITION",
            f"Cannot move case {case.case_id} from {case.status} to {status}.",
            status_code=409,
        )
    if case.type == "fraud" and status == "Closed" and not user.is_team_lead:
        raise ServiceError(
            "FORBIDDEN_ROLE",
            "Only a team lead can close a fraud case.",
            status_code=403,
        )

    before = {"status": case.status}
    case.status = status
    audit.write_entry(
        db,
        actor=user.username,
        action="case.transition",
        entity="case",
        entity_id=case.case_id,
        request_id_value=request_id,
        before=before,
        after={"status": status},
    )
    if commit:
        db.commit()
    return case


def add_case_note(
    db: Session,
    user: SessionUser,
    case: Case,
    *,
    note: str,
    request_id: str,
    commit: bool = True,
) -> Case:
    text = (note or "").strip()
    if not text:
        raise ServiceError("NOTE_REQUIRED", "A note is required.", status_code=422)

    before = {"notes": case.notes}
    stamp = clock.now().isoformat()
    addition = f"[{stamp} {user.username}] {text}"
    case.notes = f"{case.notes}\n{addition}" if case.notes else addition
    audit.write_entry(
        db,
        actor=user.username,
        action="case.note",
        entity="case",
        entity_id=case.case_id,
        request_id_value=request_id,
        before=before,
        after={"notes": case.notes},
    )
    if commit:
        db.commit()
    return case
