"""Audit entries and the readable identifiers new records get.

BR-13: every state change writes exactly one audit entry in the same transaction as the
change, carrying the request id so the platform can tie a change to the call that made
it.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session
from starlette.requests import Request

from app import clock
from app.auth import SessionUser
from app.models import AuditEntry, Case, EligibilityCheck, Notification


def request_id(request: Request) -> str:
    return getattr(request.state, "request_id", "-")


def next_id(db: Session, model, column, prefix: str, width: int = 6) -> str:
    """The next identifier in a zero-padded series, e.g. 'CAS-000015'.

    Zero padding makes the series sort the same as a string and as a number, so the
    highest existing id is simply the largest text value.

    Pending (not yet flushed) rows in this session are included, so two audit entries
    written in one request cannot collide on the same max(id).
    """
    highest = db.execute(select(func.max(column))).scalar_one_or_none()
    number = int(str(highest).rsplit("-", 1)[-1]) if highest else 0
    attr = column.key
    for obj in db.new:
        if not isinstance(obj, model):
            continue
        value = getattr(obj, attr, None)
        if isinstance(value, str) and value.startswith(f"{prefix}-"):
            try:
                number = max(number, int(value.rsplit("-", 1)[-1]))
            except ValueError:
                continue
    return f"{prefix}-{number + 1:0{width}d}"


def next_case_id(db: Session) -> str:
    return next_id(db, Case, Case.case_id, "CAS")


def next_check_id(db: Session) -> str:
    return next_id(db, EligibilityCheck, EligibilityCheck.check_id, "ELC")


def next_notification_id(db: Session) -> str:
    return next_id(db, Notification, Notification.notification_id, "NTF")


def write_entry(
    db: Session,
    *,
    actor: str,
    action: str,
    entity: str,
    entity_id: str,
    request_id_value: str,
    before: dict[str, Any] | None = None,
    after: dict[str, Any] | None = None,
) -> AuditEntry:
    """Append one audit entry without a Starlette request object."""
    entry = AuditEntry(
        audit_id=next_id(db, AuditEntry, AuditEntry.audit_id, "AUD"),
        at=clock.now(),
        actor=actor,
        action=action,
        entity=entity,
        entity_id=entity_id,
        before=before,
        after=after,
        request_id=request_id_value or "-",
    )
    db.add(entry)
    return entry


def record(
    db: Session,
    request: Request,
    user: SessionUser,
    *,
    action: str,
    entity: str,
    entity_id: str,
    before: dict[str, Any] | None = None,
    after: dict[str, Any] | None = None,
) -> AuditEntry:
    """Append one audit entry. The caller commits it with the change it describes."""
    return write_entry(
        db,
        actor=user.username,
        action=action,
        entity=entity,
        entity_id=entity_id,
        request_id_value=request_id(request),
        before=before,
        after=after,
    )
