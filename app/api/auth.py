"""Auth endpoints: token issue and current principal."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Form, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.auth_tokens import login_for_token
from app.api.deps import require_api_user
from app.api.errors import error_response
from app.api.serializers import user_payload
from app.auth import SessionUser
from app.db import get_db

router = APIRouter(tags=["auth"])


class TokenJson(BaseModel):
    username: str = Field(min_length=1)
    password: str = Field(min_length=1)


@router.post("/auth/token")
async def issue_token(
    request: Request,
    db: Session = Depends(get_db),
    username: str | None = Form(None),
    password: str | None = Form(None),
):
    """OAuth2-password style form, or JSON body with username/password."""
    user_name = username
    raw_password = password
    if user_name is None or raw_password is None:
        try:
            body = await request.json()
        except Exception:
            body = None
        if isinstance(body, dict):
            user_name = str(body.get("username") or "")
            raw_password = str(body.get("password") or "")

    if not user_name or not raw_password:
        return error_response(
            request,
            code="INVALID_CREDENTIALS",
            message="Username and password are required.",
            status_code=422,
        )

    result = login_for_token(db, user_name, raw_password)
    if result is None:
        return error_response(
            request,
            code="INVALID_CREDENTIALS",
            message="Incorrect username or password.",
            status_code=401,
        )
    token, user = result
    return {
        "access_token": token,
        "token_type": "bearer",
        "user": user_payload(user),
    }


@router.get("/me")
def me(user: SessionUser = Depends(require_api_user)):
    return user_payload(user)
