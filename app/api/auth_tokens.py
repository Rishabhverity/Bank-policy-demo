"""API authentication: bearer tokens and session cookies."""

from __future__ import annotations

from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from sqlalchemy.orm import Session
from starlette.requests import Request

from app.auth import SessionUser, authenticate, current_user
from app.config import get_settings
from app.db import get_session_factory
from app.models import User

TOKEN_MAX_AGE = 60 * 60 * 8  # eight hours
TOKEN_SALT = "bankpolicy-api-token"


def _serializer() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(get_settings().secret_key, salt=TOKEN_SALT)


def issue_token(user: User) -> str:
    return _serializer().dumps({"user_id": user.user_id, "username": user.username})


def user_from_token(db: Session, token: str) -> SessionUser | None:
    try:
        payload = _serializer().loads(token, max_age=TOKEN_MAX_AGE)
    except (BadSignature, SignatureExpired):
        return None
    user = db.get(User, payload.get("user_id"))
    if user is None or not user.is_active:
        return None
    if user.username != payload.get("username"):
        return None
    return SessionUser.from_model(user)


def bearer_token(request: Request) -> str | None:
    header = request.headers.get("Authorization") or ""
    if header.lower().startswith("bearer "):
        return header[7:].strip() or None
    return None


def resolve_api_user(request: Request, db: Session) -> SessionUser | None:
    """Bearer token wins; otherwise fall back to the signed session cookie."""
    token = bearer_token(request)
    if token:
        return user_from_token(db, token)
    return current_user(request)


def login_for_token(db: Session, username: str, password: str) -> tuple[str, SessionUser] | None:
    user = authenticate(db, username, password)
    if user is None:
        return None
    return issue_token(user), SessionUser.from_model(user)


def load_user_by_id(user_id: str) -> SessionUser | None:
    session = get_session_factory()()
    try:
        user = session.get(User, user_id)
        if user is None or not user.is_active:
            return None
        return SessionUser.from_model(user)
    finally:
        session.close()
