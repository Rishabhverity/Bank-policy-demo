"""Audit log: team-lead only view of state-change entries (screen 13)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session

from app import access
from app.auth import SessionUser, require_user
from app.db import get_db
from app.templating import render, url_for_path

router = APIRouter(include_in_schema=False)

FOOTNOTE = (
    "One entry per state change, written in the same transaction. The request id matches "
    "the X-Request-Id header on the change."
)


def _redirect(path: str, status_code: int = 302) -> RedirectResponse:
    return RedirectResponse(url_for_path(path), status_code=status_code)


def _entity_href(entity: str, entity_id: str) -> str | None:
    prefix = entity_id.split("-", 1)[0].upper() if entity_id else ""
    if prefix == "TRF" or entity == "transfer":
        return url_for_path(f"/transfers/{entity_id}")
    if prefix == "CAS" or entity == "case":
        return url_for_path(f"/cases/{entity_id}")
    if prefix == "NTF" or entity == "notification":
        return url_for_path("/notifications")
    if prefix in {"P01", "P02", "P03", "P04", "P05"} or entity == "policy":
        return url_for_path(f"/policies/{entity_id}")
    return None


@router.get("/audit")
def audit_log(
    request: Request,
    entity: str = "",
    actor: str = "",
    entity_id: str = "",
    user: SessionUser = Depends(require_user),
    db: Session = Depends(get_db),
):
    """Team leads only; other roles are sent back to their dashboard."""
    if not user.is_team_lead:
        return _redirect("/dashboard")

    entities, actors = access.audit_filter_options(db)
    entries = access.list_audit_entries(
        db,
        entity=entity or None,
        actor=actor or None,
        entity_id=entity_id or None,
    )
    names = access.username_display_names(db)

    return render(
        request,
        "audit.html",
        user=user,
        active_nav="audit",
        entries=entries,
        entity_options=entities,
        actor_options=actors,
        filters={"entity": entity, "actor": actor, "entity_id": entity_id},
        actor_name=lambda username: names.get(username, username),
        entity_href=_entity_href,
        footnote=FOOTNOTE,
    )
