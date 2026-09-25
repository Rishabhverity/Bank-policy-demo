"""Policy library: list and read the versions inside the user's entitlement (screen 12)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session

from app import access
from app.auth import SessionUser, require_user
from app.db import get_db
from app.templating import render, url_for_path

router = APIRouter(include_in_schema=False)

TEAM_LEAD_NOTICE = (
    "You are a team lead, so draft and superseded versions are visible and labelled. "
    "cs_agents see only the current approved version within their entitlement."
)


def _redirect(path: str, status_code: int = 302) -> RedirectResponse:
    return RedirectResponse(url_for_path(path), status_code=status_code)


def _library(
    request: Request,
    user: SessionUser,
    db: Session,
    *,
    selected_id: str = "",
    version: str = "",
    show_all: bool = False,
    status_code: int = 200,
):
    # Only team leads may opt into draft and superseded rows (BR-11).
    show_all = bool(show_all and user.is_team_lead)
    versions = access.list_policy_versions(db, user, show_all=show_all)

    selected = None
    if selected_id:
        selected = access.policy_version_by_id(
            db, user, selected_id, version or None, show_all=show_all
        )
    if selected is None and versions:
        # Prefer P02 (Settlement) — the detail the policy-library mockup shows.
        selected = next(
            (
                row
                for row in versions
                if row.policy_id == "P02"
                and row.is_current
                and row.approval_status == "Approved"
            ),
            None,
        ) or next(
            (row for row in versions if row.is_current and row.approval_status == "Approved"),
            versions[0],
        )

    return render(
        request,
        "policies.html",
        status_code=status_code,
        user=user,
        active_nav="policies",
        versions=versions,
        selected=selected,
        show_all=show_all,
        is_team_lead=user.is_team_lead,
        team_lead_notice=TEAM_LEAD_NOTICE,
        applies_to=access.applies_to_label,
    )


@router.get("/policies")
def policy_library(
    request: Request,
    show_all: str = "",
    policy: str = "",
    version: str = "",
    user: SessionUser = Depends(require_user),
    db: Session = Depends(get_db),
):
    return _library(
        request,
        user,
        db,
        selected_id=policy,
        version=version,
        show_all=show_all in {"1", "true", "on", "yes"},
    )


@router.get("/policies/{policy_id}")
def policy_detail(
    request: Request,
    policy_id: str,
    version: str = "",
    show_all: str = "",
    user: SessionUser = Depends(require_user),
    db: Session = Depends(get_db),
):
    show = show_all in {"1", "true", "on", "yes"}
    selected = access.policy_version_by_id(
        db, user, policy_id, version or None, show_all=bool(show and user.is_team_lead)
    )
    if selected is None:
        # Outside entitlement looks like not found (BR-12).
        return render(
            request,
            "not_found.html",
            user=user,
            active_nav="policies",
            heading="Policy not found",
            message=f"No policy {policy_id.upper()} is available to you.",
            back_label="Back to policies",
            back_href=url_for_path("/policies"),
            status_code=404,
        )
    return _library(
        request,
        user,
        db,
        selected_id=policy_id,
        version=version or selected.version,
        show_all=show,
    )
