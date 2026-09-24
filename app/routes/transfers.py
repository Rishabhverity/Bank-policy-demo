"""Transfers list (screen 05) and transfer detail (screen 06)."""

from __future__ import annotations

from datetime import date, datetime, timedelta

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.orm import Session

from app import access, clock, recent
from app.auth import SessionUser, require_user
from app.db import get_db
from app.formatting import TRANSFER_TYPE_LABELS
from app.models import Policy
from app.templating import render, url_for_path

router = APIRouter(include_in_schema=False)

#: Status filter options, in the order the design shows them.
STATUS_OPTIONS = ("Pending", "Settled", "Scheduled", "Executed", "Cancelled", "Returned")

TYPE_OPTIONS = tuple(TRANSFER_TYPE_LABELS.items())

#: The default window on first load: the last 30 days up to the business date.
DEFAULT_WINDOW = timedelta(days=30)

DATE_INPUT_FORMATS = ("%d %b %Y", "%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y")

#: Actions offered on the detail page. The behaviour behind each one is a later phase.
ACTION_LABELS = {
    "cancel": "Cancel transfer",
    "check-recovery-eligibility": "Check recovery eligibility",
    "report-as-unauthorised": "Report as unauthorised",
    "send-notification": "Send notification",
}

#: Policy quoted when a settled transfer cannot be cancelled (BR-01, AC-2).
SETTLEMENT_POLICY_ID = "P02"
RECOVERY_POLICY_ID = "P03"

CANCELLATION_UNAVAILABLE = "Standard cancellation is not available after settlement."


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
    return f"{value:%d %b %Y}"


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


def _actions(transfer) -> list[dict[str, str]]:
    """Buttons on the detail page, primary first."""
    actions: list[dict[str, str]] = []
    cancellable = transfer.status == "Pending" or (
        transfer.status == "Scheduled"
        and transfer.scheduled_for is not None
        and transfer.scheduled_for > clock.now()
    )
    if cancellable:
        actions.append({"key": "cancel", "style": "btn-danger"})
    elif transfer.type == "international" and transfer.status == "Settled":
        actions.append({"key": "check-recovery-eligibility", "style": "btn-teal"})
    actions.append({"key": "report-as-unauthorised", "style": "btn-outline"})
    actions.append({"key": "send-notification", "style": "btn-outline"})
    for action in actions:
        action["label"] = ACTION_LABELS[action["key"]]
        action["href"] = url_for_path(
            f"/transfers/{transfer.transfer_id}/actions/{action['key']}"
        )
    return actions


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
    return render(
        request,
        "transfer_detail.html",
        user=user,
        active_nav="transfers",
        transfer=transfer,
        timeline=access.status_timeline(transfer),
        actions=_actions(transfer),
        cancellation_message=CANCELLATION_UNAVAILABLE,
        settlement_policy=db.get(Policy, SETTLEMENT_POLICY_ID),
        recovery_policy=db.get(Policy, RECOVERY_POLICY_ID),
    )


@router.get("/transfers/{transfer_id}/actions/{action}")
def transfer_action_stub(
    request: Request,
    transfer_id: str,
    action: str,
    user: SessionUser = Depends(require_user),
    db: Session = Depends(get_db),
):
    """Landing page for the action buttons until the write side is built."""
    transfer = access.visible_transfer(db, user, transfer_id.upper())
    if transfer is None or action not in ACTION_LABELS:
        return _not_found(request, user, transfer_id)
    return render(
        request,
        "placeholder.html",
        user=user,
        active_nav="transfers",
        heading=f"{ACTION_LABELS[action]} · {transfer.transfer_id}",
    )
