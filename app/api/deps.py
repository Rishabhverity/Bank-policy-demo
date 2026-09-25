"""FastAPI dependencies for /api/v1."""

from __future__ import annotations

from collections.abc import Generator

from fastapi import Depends, Request
from sqlalchemy.orm import Session

from app.api.auth_tokens import resolve_api_user
from app.auth import SessionUser
from app.db import get_db
from app.services.errors import ServiceError


def request_id(request: Request) -> str:
    return getattr(request.state, "request_id", "-")


def require_api_user(
    request: Request,
    db: Session = Depends(get_db),
) -> SessionUser:
    user = resolve_api_user(request, db)
    if user is None:
        raise ServiceError("UNAUTHORIZED", "Authentication required.", status_code=401)
    return user


def require_team_lead(user: SessionUser = Depends(require_api_user)) -> SessionUser:
    if not user.is_team_lead:
        raise ServiceError(
            "FORBIDDEN_ROLE",
            "This endpoint is limited to team leads.",
            status_code=403,
        )
    return user


def get_request_id(request: Request) -> str:
    return request_id(request)


# Re-export for route modules
DbSession = Generator[Session, None, None]
