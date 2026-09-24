"""Cases: the queue and the case record with the team lead's approval (screen 10)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session

from app import access, audit, clock, rules
from app.auth import SessionUser, csrf_valid, require_user
from app.db import get_db
from app.models import Case
from app.templating import render, url_for_path

router = APIRouter(include_in_schema=False)

STATUS_OPTIONS = (
    "Awaiting approval",
    "Open",
    "In progress",
    "Under review",
    "Closed",
    "Rejected",
)

TYPE_OPTIONS = (("recovery", "Recovery"), ("fraud", "Fraud"))

#: BR-07, AC-11: the banner above a recovery case that a cs_agent cannot approve.
APPROVAL_NOTICE = (
    "This recovery exceeds 10,000 EUR equivalent, so a team lead must approve it before "
    "work starts. cs_agents cannot approve."
)

FORBIDDEN_ROLE = "Only a team lead can approve or reject a case."

REJECT_NOTE_REQUIRED = "A decision note is required when rejecting a case."

STALE_FORM = "That form expired. Please try again."


def _redirect(path: str, status_code: int = 303) -> RedirectResponse:
    return RedirectResponse(url_for_path(path), status_code=status_code)


def _not_found(request: Request, user: SessionUser, case_id: str):
    return render(
        request,
        "not_found.html",
        user=user,
        active_nav="cases",
        heading="Case not found",
        message=f"No case {case_id} is available to you.",
        back_label="Back to cases",
        back_href=url_for_path("/cases"),
        status_code=404,
    )


@router.get("/cases")
def case_list(
    request: Request,
    status: str = "",
    kind: str = Query("", alias="type"),
    user: SessionUser = Depends(require_user),
    db: Session = Depends(get_db),
):
    chosen_status = status if status in STATUS_OPTIONS else ""
    chosen_type = kind if kind in dict(TYPE_OPTIONS) else ""
    cases = access.list_cases(db, user, status=chosen_status, kind=chosen_type)
    return render(
        request,
        "cases.html",
        user=user,
        active_nav="cases",
        cases=cases,
        names=access.display_names(db),
        status_options=STATUS_OPTIONS,
        type_options=TYPE_OPTIONS,
        filters={"status": chosen_status, "type": chosen_type},
        page_size=access.PAGE_SIZE,
    )


def _case_context(
    request: Request,
    user: SessionUser,
    db: Session,
    case: Case,
    **extra: object,
) -> dict:
    transfer = case.transfer
    names = access.display_names(db)
    check = db.get(EligibilityCheck, case.eligibility_check_id) if case.eligibility_check_id else None
    context = {
        "user": user,
        "active_nav": "cases",
        "case": case,
        "transfer": transfer,
        "customer": transfer.customer,
        "opened_by_name": names.get(case.opened_by, case.opened_by),
        "approved_by_name": names.get(case.approved_by or "", case.approved_by),
        "check": case.eligibility_check_id and db.get(_CHECK, case.eligibility_check_id),
        "settled_days": (
            rules.day_phrase(rules.days_since(transfer.settled_at))
            if transfer.settled_at
            else ""
        ),
        "awaiting_approval": case.status == "Awaiting approval",
        "approval_notice": APPROVAL_NOTICE,
        "can_decide": user.is_team_lead,
        "decision_note": case.decision_note or "",
        "error": None,
    }
    context.pop("check") if check else None
    context.update(extra)
    return context


@router.get("/cases/{case_id}")
def case_detail(
    request: Request,
    case_id: str,
    user: SessionUser = Depends(require_user),
    db: Session = Depends(get_db),
):
    case = access.visible_case(db, user, case_id.upper())
    if case is None:
        return _not_found(request, user, case_id)
    return render(request, "case_detail.html", **_case_context(request, user, db, case))


def _decide(
    request: Request,
    user: SessionUser,
    db: Session,
    case: Case,
    *,
    approved: bool,
    note: str,
):
    """BR-07: a team lead moves a recovery case out of Awaiting approval."""
    now = clock.now()
    before = {"status": case.status, "approved_by": case.approved_by}
    case.status = "Open" if approved else "Rejected"
    case.approved_by = user.user_id
    case.decision_note = note
    case.decided_at = now
    audit.record(
        db,
        request,
        user,
        action="case.approve" if approved else "case.reject",
        entity="case",
        entity_id=case.case_id,
        before=before,
        after={"status": case.status, "approved_by": user.user_id, "decision_note": note},
    )
    db.commit()


@router.post("/cases/{case_id}/{decision}")
async def case_decision(
    request: Request,
    case_id: str,
    decision: str,
    user: SessionUser = Depends(require_user),
    db: Session = Depends(get_db),
):
    case = access.visible_case(db, user, case_id.upper())
    if case is None or decision not in ("approve", "reject"):
        return _not_found(request, user, case_id)

    form = await request.form()
    note = str(form.get("decision_note") or "").strip()

    def refuse(code: str, message: str, status_code: int):
        return render(
            request,
            "case_detail.html",
            status_code=status_code,
            **_case_context(
                request,
                user,
                db,
                case,
                decision_note=note,
                error={"code": code, "message": message},
            ),
        )

    if not user.is_team_lead:
        return refuse("FORBIDDEN_ROLE", FORBIDDEN_ROLE, 403)
    if not csrf_valid(request, form.get("csrf_token")):
        return refuse("CSRF_INVALID", STALE_FORM, 400)
    if case.status != "Awaiting approval":
        return refuse(
            "CASE_NOT_AWAITING_APPROVAL",
            f"Case {case.case_id} is {case.status}, so there is nothing to decide.",
            409,
        )
    if decision == "reject" and not note:
        return refuse("DECISION_NOTE_REQUIRED", REJECT_NOTE_REQUIRED, 422)

    _decide(request, user, db, case, approved=decision == "approve", note=note)
    return _redirect(f"/cases/{case.case_id}")
