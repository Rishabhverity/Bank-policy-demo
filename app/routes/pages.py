"""Signed-out pages and the dashboard."""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session

from app import access, clock, recent
from app.auth import (
    SessionUser,
    authenticate,
    csrf_valid,
    current_user,
    end_session,
    require_user,
    start_session,
)
from app.db import get_db
from app.templating import render, url_for_path

router = APIRouter(include_in_schema=False)

INVALID_CREDENTIALS = "Username or password is incorrect."
STALE_FORM = "That form expired. Please try signing in again."

#: How many transfers the dashboard's recently viewed card shows.
RECENT_TRANSFERS = 4


def _redirect(path: str, status_code: int = 302) -> RedirectResponse:
    return RedirectResponse(url_for_path(path), status_code=status_code)


def _date_label(moment: datetime) -> str:
    return f"{moment:%A} {moment.day} {moment:%B %Y}"


def _greeting(moment: datetime) -> str:
    if moment.hour < 12:
        return "Good morning"
    if moment.hour < 17:
        return "Good afternoon"
    return "Good evening"


@router.get("/")
def root(request: Request):
    if current_user(request) is not None:
        return _redirect("/dashboard")
    return _redirect("/login")


@router.get("/login")
def login_form(request: Request):
    if current_user(request) is not None:
        return _redirect("/dashboard")
    return render(request, "login.html")


@router.post("/login")
async def login_submit(request: Request, db: Session = Depends(get_db)):
    form = await request.form()
    username = str(form.get("username") or "")
    password = str(form.get("password") or "")

    if not csrf_valid(request, form.get("csrf_token")):
        return render(request, "login.html", error=STALE_FORM, username=username, status_code=400)

    user = authenticate(db, username, password)
    if user is None:
        return render(request, "login.html", error=INVALID_CREDENTIALS, username=username)

    start_session(request, user)
    return _redirect("/dashboard", status_code=303)


@router.post("/logout")
async def logout(request: Request):
    form = await request.form()
    if not csrf_valid(request, form.get("csrf_token")):
        return _redirect("/dashboard", status_code=303)
    end_session(request)
    return _redirect("/login", status_code=303)


@router.get("/dashboard")
def dashboard(
    request: Request,
    user: SessionUser = Depends(require_user),
    db: Session = Depends(get_db),
):
    local_now = clock.now_display()
    history = recent.recent_transfer_ids(request)
    recent_transfers = access.transfers_by_id(db, user, history)[:RECENT_TRANSFERS]
    if not recent_transfers:
        # Nothing viewed in this session yet: the latest activity in scope stands in.
        recent_transfers = access.list_transfers(db, user)[:RECENT_TRANSFERS]

    return render(
        request,
        "dashboard.html",
        user=user,
        active_nav="dashboard",
        today_label=_date_label(local_now),
        greeting=_greeting(local_now),
        counters=access.dashboard_counters(db, user),
        my_cases=access.open_cases_for(db, user),
        recent_transfers=recent_transfers,
    )
