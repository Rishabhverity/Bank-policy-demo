"""Notification template, preview, and queue endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import access
from app.api.deps import get_request_id, require_api_user
from app.api.serializers import notification_payload, template_payload
from app.auth import SessionUser
from app.db import get_db
from app.models import Notification
from app.services import notifications as notification_service

router = APIRouter(tags=["notifications"])


class PreviewBody(BaseModel):
    template_id: str
    customer_id: str
    case_id: str = ""
    transfer_id: str = ""


class CreateBody(BaseModel):
    template_id: str
    customer_id: str
    case_id: str = ""
    transfer_id: str = ""


@router.get("/notification-templates")
def list_templates(
    user: SessionUser = Depends(require_api_user),
    db: Session = Depends(get_db),
):
    templates = access.approved_templates(db)
    return {"items": [template_payload(row) for row in templates], "count": len(templates)}


@router.post("/notifications/preview")
def preview(
    body: PreviewBody,
    user: SessionUser = Depends(require_api_user),
    db: Session = Depends(get_db),
):
    return notification_service.preview_notification(
        db,
        user,
        template_id=body.template_id,
        customer_id=body.customer_id,
        case_id=body.case_id,
        transfer_id=body.transfer_id,
    )


@router.post("/notifications", status_code=201)
def create_notification(
    body: CreateBody,
    user: SessionUser = Depends(require_api_user),
    db: Session = Depends(get_db),
    rid: str = Depends(get_request_id),
):
    notification = notification_service.queue_notification(
        db,
        user,
        template_id=body.template_id,
        customer_id=body.customer_id,
        case_id=body.case_id,
        transfer_id=body.transfer_id,
        request_id=rid,
    )
    return notification_payload(notification)


@router.get("/notifications")
def list_notifications(
    user: SessionUser = Depends(require_api_user),
    db: Session = Depends(get_db),
):
    # Scoped indirectly: only notifications for customers the user can see.
    customers = {c.customer_id for c in access.customers_for_notification(db, user)}
    stmt = (
        select(Notification)
        .where(Notification.customer_id.in_(customers) if customers else False)
        .order_by(Notification.created_at.desc())
        .limit(access.PAGE_SIZE)
    )
    rows = list(db.execute(stmt).scalars()) if customers else []
    return {"items": [notification_payload(row) for row in rows], "count": len(rows)}
