"""Customer read endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.orm import Session

from app import access
from app.api.deps import require_api_user
from app.api.errors import error_response
from app.api.serializers import account_payload, customer_payload
from app.auth import SessionUser
from app.db import get_db

router = APIRouter(tags=["customers"])


@router.get("/customers")
def list_customers(
    request: Request,
    q: str = Query(""),
    user: SessionUser = Depends(require_api_user),
    db: Session = Depends(get_db),
):
    rows = access.search_customers(db, user, q)
    return {
        "items": [
            {**customer_payload(customer), "account_count": count}
            for customer, count in rows
        ],
        "count": len(rows),
    }


@router.get("/customers/{customer_id}")
def get_customer(
    request: Request,
    customer_id: str,
    user: SessionUser = Depends(require_api_user),
    db: Session = Depends(get_db),
):
    customer = access.visible_customer(db, user, customer_id.upper())
    if customer is None:
        return error_response(
            request,
            code="NOT_FOUND",
            message=f"Customer {customer_id.upper()} was not found.",
            status_code=404,
        )
    return customer_payload(customer)


@router.get("/customers/{customer_id}/accounts")
def get_customer_accounts(
    request: Request,
    customer_id: str,
    user: SessionUser = Depends(require_api_user),
    db: Session = Depends(get_db),
):
    customer = access.visible_customer(db, user, customer_id.upper())
    if customer is None:
        return error_response(
            request,
            code="NOT_FOUND",
            message=f"Customer {customer_id.upper()} was not found.",
            status_code=404,
        )
    accounts = access.customer_accounts(db, customer.customer_id)
    return {"items": [account_payload(row) for row in accounts], "count": len(accounts)}
