"""Customer search (screen 03) and customer profile (screen 04)."""

from __future__ import annotations

import re

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session

from app import access
from app.auth import SessionUser, require_user
from app.db import get_db
from app.templating import render, url_for_path

router = APIRouter(include_in_schema=False)

TRANSFER_ID_PATTERN = re.compile(r"^TRF-\d{1,10}$", re.IGNORECASE)


@router.get("/customers")
def customer_search(
    request: Request,
    q: str = "",
    user: SessionUser = Depends(require_user),
    db: Session = Depends(get_db),
):
    query = q.strip()

    # The dashboard search box accepts transfer ids too, so send those to the transfer.
    if TRANSFER_ID_PATTERN.match(query):
        transfer_id = query.upper()
        if access.visible_transfer(db, user, transfer_id) is not None:
            return RedirectResponse(url_for_path(f"/transfers/{transfer_id}"), status_code=302)

    results = access.search_customers(db, user, query)
    return render(
        request,
        "customers.html",
        user=user,
        active_nav="customers",
        query=q,
        results=results,
        entitlement_notice=access.entitlement_notice(user),
        page_size=access.PAGE_SIZE,
    )


@router.get("/customers/{customer_id}")
def customer_profile(
    request: Request,
    customer_id: str,
    user: SessionUser = Depends(require_user),
    db: Session = Depends(get_db),
):
    customer = access.visible_customer(db, user, customer_id.upper())
    if customer is None:
        # BR-12: outside the entitlement looks exactly like not existing.
        return render(
            request,
            "not_found.html",
            user=user,
            active_nav="customers",
            heading="Customer not found",
            message=f"No customer {customer_id} is available to you.",
            back_label="Back to customers",
            back_href=url_for_path("/customers"),
            status_code=404,
        )

    return render(
        request,
        "customer_profile.html",
        user=user,
        active_nav="customers",
        customer=customer,
        accounts=access.customer_accounts(db, customer.customer_id),
        transfers=access.customer_transfers(db, customer.customer_id),
        open_cases=access.open_case_count(db, user, customer.customer_id),
    )
