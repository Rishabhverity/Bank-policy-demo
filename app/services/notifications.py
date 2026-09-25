"""Notification preview and queue (BR-10)."""

from __future__ import annotations

import re

from sqlalchemy.orm import Session

from app import access, audit, clock, rules
from app.auth import SessionUser
from app.formatting import long_date, money
from app.models import Case, Notification, NotificationTemplate
from app.services.errors import ServiceError

PLACEHOLDER = re.compile(r"\{([a-z_]+)\}")
TEMPLATE_REQUIRED = "Choose an approved template. Free-text notifications are not allowed."
CUSTOMER_REQUIRED = "Choose a customer before queuing a notification."


def placeholder_values(customer_name: str, case: Case | None, transfer) -> dict[str, str]:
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


def render_template(template: NotificationTemplate, values: dict[str, str]) -> str:
    def replace(match: re.Match[str]) -> str:
        return values.get(match.group(1), match.group(0))

    return PLACEHOLDER.sub(replace, template.body)


def unresolved_placeholders(body: str) -> list[str]:
    return sorted({match.group(1) for match in PLACEHOLDER.finditer(body)})


def preview_notification(
    db: Session,
    user: SessionUser,
    *,
    template_id: str,
    customer_id: str,
    case_id: str = "",
    transfer_id: str = "",
) -> dict:
    customer = access.visible_customer(db, user, customer_id.upper()) if customer_id else None
    if customer is None:
        raise ServiceError("CUSTOMER_REQUIRED", CUSTOMER_REQUIRED, status_code=422)

    template = db.get(NotificationTemplate, template_id)
    if not rules.template_is_sendable(template):
        raise ServiceError("TEMPLATE_NOT_APPROVED", TEMPLATE_REQUIRED, status_code=422)

    case = access.visible_case(db, user, case_id.upper()) if case_id else None
    transfer = None
    if case is not None:
        transfer = case.transfer
    elif transfer_id:
        transfer = access.visible_transfer(db, user, transfer_id.upper())

    values = placeholder_values(customer.full_name, case, transfer)
    rendered = render_template(template, values)
    unresolved = unresolved_placeholders(rendered)
    if unresolved:
        raise ServiceError(
            "PLACEHOLDER_UNRESOLVED",
            "Unresolved placeholders: " + ", ".join(unresolved),
            status_code=422,
        )
    return {
        "template_id": template.template_id,
        "customer_id": customer.customer_id,
        "case_id": case.case_id if case else None,
        "transfer_id": transfer.transfer_id if transfer else None,
        "rendered_body": rendered,
        "placeholders": values,
    }


def queue_notification(
    db: Session,
    user: SessionUser,
    *,
    template_id: str,
    customer_id: str,
    case_id: str = "",
    transfer_id: str = "",
    request_id: str,
    commit: bool = True,
) -> Notification:
    preview = preview_notification(
        db,
        user,
        template_id=template_id,
        customer_id=customer_id,
        case_id=case_id,
        transfer_id=transfer_id,
    )
    now = clock.now()
    notification = Notification(
        notification_id=audit.next_notification_id(db),
        template_id=preview["template_id"],
        customer_id=preview["customer_id"],
        case_id=preview["case_id"],
        rendered_body=preview["rendered_body"],
        delivery_status="queued",
        created_at=now,
        created_by=user.user_id,
    )
    db.add(notification)
    audit.write_entry(
        db,
        actor=user.username,
        action="notification.queue",
        entity="notification",
        entity_id=notification.notification_id,
        request_id_value=request_id,
        after={
            "template": notification.template_id,
            "customer_id": notification.customer_id,
            "case_id": notification.case_id,
            "delivery_status": "queued",
        },
    )
    if commit:
        db.commit()
        db.refresh(notification)
    return notification
