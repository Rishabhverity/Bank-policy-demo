"""Transfers: list (05), detail (06), cancellation (07), recovery (08) and fraud (09)."""

from __future__ import annotations

from datetime import date, datetime, timedelta

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session

from app import access, audit, clock, recent, rules
from app.auth import SessionUser, csrf_valid, require_user
from app.db import get_db
from app.formatting import TRANSFER_TYPE_LABELS
from app.models import Case, EligibilityCheck, Policy, Transfer
from app.templating import render, url_for_path

router = APIRouter(include_in_schema=False)

#: Status filter options, in the order the design shows them.
STATUS_OPTIONS = ("Pending", "Settled", "Scheduled", "Executed", "Cancelled", "Returned")

TYPE_OPTIONS = tuple(TRANSFER_TYPE_LABELS.items())

#: The default window on first load: the last 30 days up to the business date.
DEFAULT_WINDOW = timedelta(days=30)

DATE_INPUT_FORMATS = ("%d %b %Y", "%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y")

#: Policy quoted when a settled transfer cannot be cancelled (BR-01, AC-2).
SETTLEMENT_POLICY_ID = rules.POLICY_SETTLEMENT

CANCELLATION_UNAVAILABLE = "Standard cancellation is not available after settlement."

STALE_FORM = "That form expired. Please try again."

FORBIDDEN_ROLE = "Only a team lead can clear a fraud flag."

CLEAR_NOTE_REQUIRED = "A note is required when clearing the fraud flag."


def _parse_date(value: str | None) -> date | None:
    text = (value or "").strip()
    if not text:
        return None
    for pattern in DATE_INPUT_FORMATS:
        try:
            return datetime.strptime(text, pattern).date()
        except ValueError:
            continue
    return None


def _label_date(value: date) -> str:
    """Value for HTML date inputs (YYYY-MM-DD)."""
    return value.isoformat()


def _redirect(path: str, status_code: int = 303) -> RedirectResponse:
    return RedirectResponse(url_for_path(path), status_code=status_code)


@router.get("/transfers")
def transfer_list(
    request: Request,
    status: str = "",
    kind: str = Query("", alias="type"),
    date_from: str = "",
    date_to: str = "",
    reference: str = "",
    user: SessionUser = Depends(require_user),
    db: Session = Depends(get_db),
):
    today = clock.now_display().date()
    default_from = today - DEFAULT_WINDOW

    # The filters only bite once the form has been submitted; a bare /transfers shows
    # everything in scope with the default window in the inputs, as the mockup does.
    applied = bool(request.query_params)
    from_date = _parse_date(date_from) if applied else None
    to_date = _parse_date(date_to) if applied else None

    chosen_status = status if status in STATUS_OPTIONS else ""
    chosen_type = kind if kind in TRANSFER_TYPE_LABELS else ""

    transfers = access.list_transfers(
        db,
        user,
        status=chosen_status,
        kind=chosen_type,
        date_from=clock.day_start(from_date) if from_date else None,
        date_to=clock.day_end(to_date) if to_date else None,
        reference=reference,
    )

    return render(
        request,
        "transfers.html",
        user=user,
        active_nav="transfers",
        transfers=transfers,
        status_options=STATUS_OPTIONS,
        type_options=TYPE_OPTIONS,
        filters={
            "status": chosen_status,
            "type": chosen_type,
            "date_from": _label_date(from_date) if from_date else _label_date(default_from),
            "date_to": _label_date(to_date) if to_date else _label_date(today),
            "reference": reference,
        },
        page_size=access.PAGE_SIZE,
    )


def _not_found(request: Request, user: SessionUser, transfer_id: str):
    # BR-12: outside the entitlement looks exactly like not existing.
    return render(
        request,
        "not_found.html",
        user=user,
        active_nav="transfers",
        heading="Transfer not found",
        message=f"No transfer {transfer_id} is available to you.",
        back_label="Back to transfers",
        back_href=url_for_path("/transfers"),
        status_code=404,
    )


def _actions(
    transfer: Transfer,
    fraud_case: Case | None,
    user: SessionUser,
) -> list[dict[str, object]]:
    """Buttons on the detail page, primary first.

    A flagged transfer keeps Cancel and recovery visible but disabled, so the screen shows
    that those paths exist and are closed (BR-09, AC-13). Team leads also get a clear-flag
    control rendered separately with a required note.
    """
    recovery = {
        "key": "check-recovery-eligibility",
        "label": "Check recovery eligibility",
        "style": "btn-teal",
        "href": url_for_path(f"/transfers/{transfer.transfer_id}/recovery"),
    }
    report = {
        "key": "report-as-unauthorised",
        "label": "Report as unauthorised",
        "style": "btn-outline",
        "method": "post",
        "href": url_for_path(f"/transfers/{transfer.transfer_id}/report-unauthorised"),
    }
    notify = {
        "key": "send-notification",
        "label": "Send notification",
        "style": "btn-outline",
        "href": url_for_path(
            f"/notifications?customer_id={transfer.customer_id}&transfer_id={transfer.transfer_id}"
        ),
    }

    if transfer.fraud_flag:
        actions: list[dict[str, object]] = [
            {
                "key": "check-recovery-eligibility",
                "label": "Check recovery eligibility",
                "style": "btn-teal",
                "disabled": True,
            },
            {
                "key": "cancel",
                "label": "Cancel transfer",
                "style": "btn-outline",
                "disabled": True,
            },
        ]
        if fraud_case is not None:
            actions.append(
                {
                    "key": "open-fraud-case",
                    "label": f"Open fraud case {fraud_case.case_id}",
                    "style": "btn-danger",
                    "href": url_for_path(f"/cases/{fraud_case.case_id}"),
                }
            )
        return actions

    if rules.can_cancel(transfer).allowed:
        return [
            {
                "key": "cancel",
                "label": "Cancel transfer",
                "style": "btn-danger",
                "href": url_for_path(f"/transfers/{transfer.transfer_id}/cancel"),
            },
            report,
        ]

    if transfer.type == "international" and transfer.status == "Settled":
        return [recovery, report, notify]
    return [report, notify]


def _detail_context(
    request: Request,
    user: SessionUser,
    db: Session,
    transfer: Transfer,
    **extra: object,
) -> dict:
    fraud_case = access.fraud_case_for(db, transfer.transfer_id) if transfer.fraud_flag else None
    fraud_report = None
    if fraud_case is not None:
        names = access.display_names(db)
        fraud_report = (fraud_case.opened_at, names.get(fraud_case.opened_by, fraud_case.opened_by))
    context = {
        "user": user,
        "active_nav": "transfers",
        "transfer": transfer,
        "timeline": access.status_timeline(transfer, fraud_report),
        "actions": _actions(transfer, fraud_case, user),
        "fraud_case": fraud_case,
        "can_clear_fraud": bool(transfer.fraud_flag and user.is_team_lead),
        "clear_fraud_note": "",
        "cancellation_message": CANCELLATION_UNAVAILABLE,
        "settlement_policy": db.get(Policy, SETTLEMENT_POLICY_ID),
        "cancel_modal": None,
        "error": None,
    }
    context.update(extra)
    return context


def _detail(request: Request, user, db, transfer, *, status_code: int = 200, **extra):
    return render(
        request,
        "transfer_detail.html",
        status_code=status_code,
        **_detail_context(request, user, db, transfer, **extra),
    )


@router.get("/transfers/{transfer_id}")
def transfer_detail(
    request: Request,
    transfer_id: str,
    user: SessionUser = Depends(require_user),
    db: Session = Depends(get_db),
):
    transfer = access.visible_transfer(db, user, transfer_id.upper())
    if transfer is None:
        return _not_found(request, user, transfer_id)

    recent.remember_transfer(request, transfer.transfer_id)
    return _detail(request, user, db, transfer)


# ------------------------------------------------------------ 07 cancel a transfer


def _cancel_modal(transfer: Transfer, *, reason: str = "", error: str = "") -> dict:
    return {
        "reasons": rules.CANCEL_REASONS,
        "selected": reason or rules.CANCEL_REASONS[0],
        "error": error,
        "policy_id": rules.POLICY_CANCELLATION,
        "action": url_for_path(f"/transfers/{transfer.transfer_id}/cancel"),
    }


def _refused(request, user, db, transfer, decision: rules.CancelDecision):
    """Render the detail page with the refusal, changing nothing (AC-6, AC-7)."""
    status_code = 409 if decision.code == "ALREADY_CANCELLED" else 422
    return _detail(
        request,
        user,
        db,
        transfer,
        status_code=status_code,
        error={
            "code": decision.code,
            "message": decision.message,
            "policy_id": decision.policy_id,
        },
    )


@router.get("/transfers/{transfer_id}/cancel")
def cancel_form(
    request: Request,
    transfer_id: str,
    user: SessionUser = Depends(require_user),
    db: Session = Depends(get_db),
):
    """The cancellation modal, rendered over the transfer it belongs to."""
    transfer = access.visible_transfer(db, user, transfer_id.upper())
    if transfer is None:
        return _not_found(request, user, transfer_id)

    decision = rules.can_cancel(transfer)
    if not decision.allowed:
        return _refused(request, user, db, transfer, decision)
    return _detail(request, user, db, transfer, cancel_modal=_cancel_modal(transfer))


@router.post("/transfers/{transfer_id}/cancel")
async def cancel_submit(
    request: Request,
    transfer_id: str,
    user: SessionUser = Depends(require_user),
    db: Session = Depends(get_db),
):
    """BR-01 to BR-03: cancel a Pending or Scheduled transfer, with reason and audit."""
    transfer = access.visible_transfer(db, user, transfer_id.upper())
    if transfer is None:
        return _not_found(request, user, transfer_id)

    form = await request.form()
    if not csrf_valid(request, form.get("csrf_token")):
        return _detail(
            request,
            user,
            db,
            transfer,
            status_code=400,
            error={"code": "CSRF_INVALID", "message": STALE_FORM},
        )

    decision = rules.can_cancel(transfer)
    if not decision.allowed:
        return _refused(request, user, db, transfer, decision)

    reason = str(form.get("reason") or "").strip()
    confirmed = form.get("confirmed") is not None
    if reason not in rules.CANCEL_REASONS:
        return _detail(
            request,
            user,
            db,
            transfer,
            status_code=422,
            cancel_modal=_cancel_modal(
                transfer,
                reason=reason,
                error="CANCEL_REASON_REQUIRED · Choose a cancellation reason.",
            ),
        )
    if not confirmed:
        return _detail(
            request,
            user,
            db,
            transfer,
            status_code=422,
            cancel_modal=_cancel_modal(
                transfer,
                reason=reason,
                error="CONFIRMATION_REQUIRED · Confirm the cancellation with the customer first.",
            ),
        )

    before = {"status": transfer.status, "cancelled_at": None, "cancel_reason": None}
    now = clock.now()
    transfer.status = "Cancelled"
    transfer.cancelled_at = now
    transfer.cancel_reason = reason
    transfer.updated_at = now
    audit.record(
        db,
        request,
        user,
        action="transfer.cancel",
        entity="transfer",
        entity_id=transfer.transfer_id,
        before=before,
        after={
            "status": "Cancelled",
            "cancelled_at": now.isoformat(),
            "cancel_reason": reason,
            "policy_refs": [decision.policy_id],
        },
    )
    db.commit()
    return _redirect(f"/transfers/{transfer.transfer_id}")


# ------------------------------------------------------ 08 recovery eligibility


def _recovery_context(
    request: Request,
    user: SessionUser,
    db: Session,
    transfer: Transfer,
    check: EligibilityCheck,
    eligibility: rules.Eligibility,
    **extra: object,
) -> dict:
    context = {
        "user": user,
        "active_nav": "transfers",
        "transfer": transfer,
        "check": check,
        "eligibility": eligibility,
        "conditions": eligibility.conditions,
        "threshold_phrase": rules.threshold_phrase(transfer.amount_minor, transfer.currency),
        "starts_as": (
            "Awaiting approval"
            if rules.needs_approval(transfer.amount_minor, transfer.currency)
            else "Open"
        ),
        "recovery_policy": db.get(Policy, rules.POLICY_RECOVERY),
        "note": "",
        "error": None,
    }
    context.update(extra)
    return context


def _eligibility_check(
    request: Request,
    user: SessionUser,
    db: Session,
    transfer: Transfer,
) -> tuple[EligibilityCheck, rules.Eligibility]:
    """Evaluate BR-04 and record the check, reusing one that is still valid.

    The check is the separate read step the book's tool contract requires, so it is a
    stored record rather than a calculation the page throws away. Re-opening the screen
    inside the validity window reuses the same ELC id instead of minting a new one.
    """
    now = clock.now()
    open_case = access.open_recovery_case(db, transfer.transfer_id)
    eligibility = rules.evaluate_recovery(
        transfer,
        open_case_id=open_case.case_id if open_case else None,
        now=now,
    )

    previous = access.latest_check(db, transfer.transfer_id, user.user_id)
    if (
        previous is not None
        and previous.valid_until > now
        and previous.result == eligibility.result
        and list(previous.reason_codes or []) == eligibility.reason_codes
    ):
        return previous, eligibility

    check = EligibilityCheck(
        check_id=audit.next_check_id(db),
        transfer_id=transfer.transfer_id,
        performed_by=user.user_id,
        performed_at=now,
        result=eligibility.result,
        reason_codes=eligibility.reason_codes,
        valid_until=now + rules.ELIGIBILITY_VALIDITY,
    )
    db.add(check)
    audit.record(
        db,
        request,
        user,
        action="eligibility_check.create",
        entity="eligibility_check",
        entity_id=check.check_id,
        after={
            "transfer_id": transfer.transfer_id,
            "result": check.result,
            "reason_codes": check.reason_codes,
            "valid_until": check.valid_until.isoformat(),
        },
    )
    db.commit()
    return check, eligibility


@router.get("/transfers/{transfer_id}/recovery")
def recovery_page(
    request: Request,
    transfer_id: str,
    user: SessionUser = Depends(require_user),
    db: Session = Depends(get_db),
):
    transfer = access.visible_transfer(db, user, transfer_id.upper())
    if transfer is None:
        return _not_found(request, user, transfer_id)

    check, eligibility = _eligibility_check(request, user, db, transfer)
    return render(
        request,
        "recovery.html",
        **_recovery_context(request, user, db, transfer, check, eligibility),
    )


@router.post("/transfers/{transfer_id}/recovery")
async def raise_recovery(
    request: Request,
    transfer_id: str,
    user: SessionUser = Depends(require_user),
    db: Session = Depends(get_db),
):
    """BR-05 to BR-07: open a recovery case from an eligible, unexpired check."""
    transfer = access.visible_transfer(db, user, transfer_id.upper())
    if transfer is None:
        return _not_found(request, user, transfer_id)

    form = await request.form()
    note = str(form.get("note") or "").strip()

    def refuse(code: str, message: str, status_code: int):
        check, eligibility = _eligibility_check(request, user, db, transfer)
        return render(
            request,
            "recovery.html",
            status_code=status_code,
            **_recovery_context(
                request,
                user,
                db,
                transfer,
                check,
                eligibility,
                note=note,
                error={"code": code, "message": message},
            ),
        )

    if not csrf_valid(request, form.get("csrf_token")):
        return refuse("CSRF_INVALID", STALE_FORM, 400)

    now = clock.now()
    check = db.get(EligibilityCheck, str(form.get("check_id") or ""))
    if not rules.check_is_usable(check, transfer.transfer_id, now):
        return refuse(
            "ELIGIBILITY_CHECK_REQUIRED",
            "That eligibility check has expired. Check eligibility again before raising "
            "the request.",
            422,
        )

    open_case = access.open_recovery_case(db, transfer.transfer_id)
    if open_case is not None:
        return refuse(
            "CASE_ALREADY_OPEN",
            f"Recovery case {open_case.case_id} is already open on this transfer.",
            409,
        )

    eligibility = rules.evaluate_recovery(transfer, now=now)
    if not eligibility.eligible:
        return refuse(
            "NOT_ELIGIBLE",
            "This transfer is no longer eligible: "
            + " · ".join(eligibility.reason_codes),
            422,
        )

    above = rules.needs_approval(transfer.amount_minor, transfer.currency)
    case = Case(
        case_id=audit.next_case_id(db),
        type="recovery",
        transfer_id=transfer.transfer_id,
        status="Awaiting approval" if above else "Open",
        priority="Normal",
        opened_by=user.user_id,
        opened_at=now,
        eligibility_check_id=check.check_id,
        notes=note or "Recovery requested by the customer-service agent.",
    )
    db.add(case)
    audit.record(
        db,
        request,
        user,
        action="case.open",
        entity="case",
        entity_id=case.case_id,
        after={
            "type": "recovery",
            "transfer_id": transfer.transfer_id,
            "status": case.status,
            "eligibility_check_id": check.check_id,
            "amount_eur_minor": rules.eur_minor(transfer.amount_minor, transfer.currency),
        },
    )
    db.commit()
    return _redirect(f"/cases/{case.case_id}")


# -------------------------------------------------------------- 09 fraud reporting


@router.post("/transfers/{transfer_id}/report-unauthorised")
async def report_unauthorised(
    request: Request,
    transfer_id: str,
    user: SessionUser = Depends(require_user),
    db: Session = Depends(get_db),
):
    """BR-08: flag the transfer and open a high-priority fraud case in one step."""
    transfer = access.visible_transfer(db, user, transfer_id.upper())
    if transfer is None:
        return _not_found(request, user, transfer_id)

    form = await request.form()
    if not csrf_valid(request, form.get("csrf_token")):
        return _detail(
            request,
            user,
            db,
            transfer,
            status_code=400,
            error={"code": "CSRF_INVALID", "message": STALE_FORM},
        )

    if transfer.fraud_flag:
        # Already reported: repeating it changes nothing and writes no audit entry.
        return _redirect(f"/transfers/{transfer.transfer_id}")

    now = clock.now()
    transfer.fraud_flag = True
    transfer.updated_at = now
    case = Case(
        case_id=audit.next_case_id(db),
        type="fraud",
        transfer_id=transfer.transfer_id,
        status="Open",
        priority="High",
        opened_by=user.user_id,
        opened_at=now,
        notes=f"Customer reported the payment as unauthorised to {user.display_name}.",
    )
    db.add(case)
    audit.record(
        db,
        request,
        user,
        action="transfer.report_unauthorised",
        entity="transfer",
        entity_id=transfer.transfer_id,
        before={"fraud_flag": False},
        after={"fraud_flag": True, "case_id": case.case_id, "policy_refs": [rules.POLICY_FRAUD]},
    )
    audit.record(
        db,
        request,
        user,
        action="case.open",
        entity="case",
        entity_id=case.case_id,
        after={"type": "fraud", "transfer_id": transfer.transfer_id, "priority": "High"},
    )
    db.commit()
    return _redirect(f"/transfers/{transfer.transfer_id}")


@router.post("/transfers/{transfer_id}/fraud-flag/clear")
async def clear_fraud_flag(
    request: Request,
    transfer_id: str,
    user: SessionUser = Depends(require_user),
    db: Session = Depends(get_db),
):
    """BR-09: a team lead clears the fraud flag with a required note. The case is unchanged."""
    transfer = access.visible_transfer(db, user, transfer_id.upper())
    if transfer is None:
        return _not_found(request, user, transfer_id)

    form = await request.form()
    note = str(form.get("note") or "").strip()

    def refuse(code: str, message: str, status_code: int):
        return _detail(
            request,
            user,
            db,
            transfer,
            status_code=status_code,
            clear_fraud_note=note,
            error={"code": code, "message": message, "policy_id": rules.POLICY_FRAUD},
        )

    if not user.is_team_lead:
        return refuse("FORBIDDEN_ROLE", FORBIDDEN_ROLE, 403)
    if not csrf_valid(request, form.get("csrf_token")):
        return refuse("CSRF_INVALID", STALE_FORM, 400)
    if not transfer.fraud_flag:
        return refuse(
            "FRAUD_FLAG_NOT_SET",
            "This transfer is not flagged as suspected fraud.",
            409,
        )
    if not note:
        return refuse("CLEAR_NOTE_REQUIRED", CLEAR_NOTE_REQUIRED, 422)

    now = clock.now()
    transfer.fraud_flag = False
    transfer.updated_at = now
    audit.record(
        db,
        request,
        user,
        action="fraud_flag.clear",
        entity="transfer",
        entity_id=transfer.transfer_id,
        before={"fraud_flag": True},
        after={
            "fraud_flag": False,
            "note": note,
            "policy_refs": [rules.POLICY_FRAUD],
        },
    )
    db.commit()
    return _redirect(f"/transfers/{transfer.transfer_id}")


@router.get("/transfers/{transfer_id}/actions/{action}")
def transfer_action_stub(
    request: Request,
    transfer_id: str,
    action: str,
    user: SessionUser = Depends(require_user),
    db: Session = Depends(get_db),
):
    """Legacy action URLs. Send-notification now lives on /notifications."""
    transfer = access.visible_transfer(db, user, transfer_id.upper())
    if transfer is None:
        return _not_found(request, user, transfer_id)
    if action == "send-notification":
        return _redirect(
            f"/notifications?customer_id={transfer.customer_id}&transfer_id={transfer.transfer_id}"
        )
    return _not_found(request, user, transfer_id)
