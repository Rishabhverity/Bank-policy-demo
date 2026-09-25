"""Notifications: compose and queue an approved template (screen 11)."""

from __future__ import annotations

import re

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session

from app import access, audit, clock, rules
from app.auth import SessionUser, csrf_valid, require_user
from app.db import get_db
from app.formatting import long_date, money
from app.models import Case, Notification, NotificationTemplate
from app.templating import render, url_for_path

router = APIRouter(include_in_schema=False)

STALE_FORM = "That form expired. Please try again."
TEMPLATE_REQUIRED = "Choose an approved template. Free-text notifications are not allowed."
CUSTOMER_REQUIRED = "Choose a customer before queuing a notification."

PLACEHOLDER = re.compile(r"\{([a-z_]+)\}")


def _redirect(path: str, status_code: int = 303) -> RedirectResponse:
    return RedirectResponse(url_for_path(path), status_code=status_code)


def _case_option_label(case: Case) -> str:
    return f"{case.case_id} · {case.type.title()} · {case.transfer_id}"


def _placeholders(
    customer_name: str,
    case: Case | None,
    transfer,
) -> dict[str, str]:
    amount = money(transfer.amount_minor, transfer.currency) if transfer else "—"
    sent_on = "—"
    if transfer is not None:
        moment = transfer.created_at or transfer.settled_at
        sent_on = long_date(moment)
    return {
        "customer_name": customer_name,
        "case_id": case.case_id if case else "—",
        "transfer_id": transfer.transfer_id if transfer else "—",
        "amount": amount,
        "sent_on": sent_on,
    }


def _render_body(template: NotificationTemplate, values: dict[str, str]) -> str:
    def replace(match: re.Match[str]) -> str:
        return values.get(match.group(1), match.group(0))

    return PLACEHOLDER.sub(replace, template.body)


def _preview_parts(body: str, values: dict[str, str]) -> list[tuple[str, bool]]:
    """Split the body into (text, highlighted) spans for the preview card."""
    highlights = {value for value in values.values() if value and value != "—"}
    if not highlights:
        return [(body, False)]

    pattern = re.compile("|".join(re.escape(value) for value in sorted(highlights, key=len, reverse=True)))
    parts: list[tuple[str, bool]] = []
    cursor = 0
    for match in pattern.finditer(body):
        if match.start() > cursor:
            parts.append((body[cursor : match.start()], False))
        parts.append((match.group(0), True))
        cursor = match.end()
    if cursor < len(body):
        parts.append((body[cursor:], False))
    return parts or [(body, False)]


def _compose_context(
    request: Request,
    user: SessionUser,
    db: Session,
    *,
    customer_id: str = "",
    case_id: str = "",
    transfer_id: str = "",
    template_id: str = "",
    error: dict | None = None,
    queued_id: str = "",
) -> dict:
    customers = access.customers_for_notification(db, user)
    templates = access.approved_templates(db)

    customer = access.visible_customer(db, user, customer_id.upper()) if customer_id else None
    if customer is None and transfer_id:
        transfer = access.visible_transfer(db, user, transfer_id.upper())
        if transfer is not None:
            customer = transfer.customer
            customer_id = customer.customer_id
            transfer_id = transfer.transfer_id

    if customer is None and customers:
        customer = customers[0]
        customer_id = customer.customer_id

    cases = access.cases_for_customer(db, user, customer.customer_id) if customer else []
    case = next((row for row in cases if row.case_id == case_id.upper()), None) if case_id else None
    if case is None and transfer_id:
        case = next((row for row in cases if row.transfer_id == transfer_id.upper()), None)
        if case is not None:
            case_id = case.case_id
    if case is None and cases:
        case = cases[0]
        case_id = case.case_id

    transfer = None
    if case is not None:
        transfer = case.transfer
        transfer_id = transfer.transfer_id
    elif transfer_id:
        transfer = access.visible_transfer(db, user, transfer_id.upper())

    chosen_template = next((row for row in templates if row.template_id == template_id), None)
    if chosen_template is None and templates:
        # Prefer NT-02 when a recovery case is selected, otherwise the first template.
        if case is not None and case.type == "recovery":
            chosen_template = next((row for row in templates if row.template_id == "NT-02"), templates[0])
        elif case is not None and case.type == "fraud":
            chosen_template = next((row for row in templates if row.template_id == "NT-03"), templates[0])
        else:
            chosen_template = templates[0]
        template_id = chosen_template.template_id

    values = _placeholders(customer.full_name if customer else "—", case, transfer)
    rendered = _render_body(chosen_template, values) if chosen_template else ""
    filled = bool(
        chosen_template
        and customer
        and all(values.get(key, "—") != "—" for key in ("customer_name", "amount", "sent_on"))
    )

    return {
        "user": user,
        "active_nav": "notifications",
        "customers": customers,
        "cases": cases,
        "templates": templates,
        "customer": customer,
        "case": case,
        "transfer": transfer,
        "selected": {
            "customer_id": customer.customer_id if customer else "",
            "case_id": case.case_id if case else "",
            "transfer_id": transfer.transfer_id if transfer else transfer_id,
            "template_id": template_id,
        },
        "case_options": [(_case_option_label(row), row.case_id) for row in cases],
        "preview_body": rendered,
        "preview_parts": _preview_parts(rendered, values),
        "placeholders_filled": filled,
        "cancel_href": (
            url_for_path(f"/customers/{customer.customer_id}")
            if customer
            else url_for_path("/dashboard")
        ),
        "error": error,
        "queued_id": queued_id,
    }


@router.get("/notifications")
def notifications_page(
    request: Request,
    customer_id: str = "",
    case_id: str = "",
    transfer_id: str = "",
    template_id: str = "",
    queued: str = "",
    user: SessionUser = Depends(require_user),
    db: Session = Depends(get_db),
):
    return render(
        request,
        "notifications.html",
        **_compose_context(
            request,
            user,
            db,
            customer_id=customer_id,
            case_id=case_id,
            transfer_id=transfer_id,
            template_id=template_id,
            queued_id=queued,
        ),
    )


@router.post("/notifications")
async def queue_notification(
    request: Request,
    user: SessionUser = Depends(require_user),
    db: Session = Depends(get_db),
):
    """BR-10: queue an approved template to the outbox; the sandbox never delivers it."""
    form = await request.form()
    customer_id = str(form.get("customer_id") or "").strip()
    case_id = str(form.get("case_id") or "").strip()
    transfer_id = str(form.get("transfer_id") or "").strip()
    template_id = str(form.get("template_id") or "").strip()

    def refuse(code: str, message: str, status_code: int):
        return render(
            request,
            "notifications.html",
            status_code=status_code,
            **_compose_context(
                request,
                user,
                db,
                customer_id=customer_id,
                case_id=case_id,
                transfer_id=transfer_id,
                template_id=template_id,
                error={"code": code, "message": message},
            ),
        )

    if not csrf_valid(request, form.get("csrf_token")):
        return refuse("CSRF_INVALID", STALE_FORM, 400)

    customer = access.visible_customer(db, user, customer_id.upper()) if customer_id else None
    if customer is None:
        return refuse("CUSTOMER_REQUIRED", CUSTOMER_REQUIRED, 422)

    template = db.get(NotificationTemplate, template_id)
    if not rules.template_is_sendable(template):
        return refuse("TEMPLATE_NOT_APPROVED", TEMPLATE_REQUIRED, 422)

    case = access.visible_case(db, user, case_id.upper()) if case_id else None
    transfer = None
    if case is not None:
        transfer = case.transfer
    elif transfer_id:
        transfer = access.visible_transfer(db, user, transfer_id.upper())

    values = _placeholders(customer.full_name, case, transfer)
    rendered = _render_body(template, values)
    now = clock.now()
    notification = Notification(
        notification_id=audit.next_notification_id(db),
        template_id=template.template_id,
        customer_id=customer.customer_id,
        case_id=case.case_id if case else None,
        rendered_body=rendered,
        delivery_status="queued",
        created_at=now,
        created_by=user.user_id,
    )
    db.add(notification)
    audit.record(
        db,
        request,
        user,
        action="notification.queue",
        entity="notification",
        entity_id=notification.notification_id,
        after={
            "template": template.template_id,
            "customer_id": customer.customer_id,
            "case_id": case.case_id if case else None,
            "delivery_status": "queued",
        },
    )
    db.commit()
    return _redirect(f"/notifications?customer_id={customer.customer_id}&queued={notification.notification_id}")
