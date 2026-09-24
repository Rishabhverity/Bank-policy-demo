"""Session authentication, CSRF tokens, and password hashing."""

from __future__ import annotations

import logging
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta

from passlib.context import CryptContext
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.requests import Request

from app import clock
from app.models import User

SESSION_USER_KEY = "user"
SESSION_LAST_SEEN_KEY = "last_seen"
SESSION_CSRF_KEY = "csrf"
IDLE_TIMEOUT = timedelta(minutes=30)

#: Every business line the application knows about, for the "All lines" label.
ALL_BUSINESS_LINES = ("retail", "business")

# passlib 1.7.4 probes bcrypt.__about__, which bcrypt 4.x removed; the probe is
# trapped internally but still logs a traceback on first hash.
logging.getLogger("passlib.handlers.bcrypt").setLevel(logging.ERROR)

_pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")


def hash_password(raw_password: str) -> str:
    return _pwd_context.hash(raw_password)


def verify_password(raw_password: str, password_hash: str) -> bool:
    try:
        return _pwd_context.verify(raw_password, password_hash)
    except ValueError:
        return False


@dataclass(frozen=True)
class SessionUser:
    """The signed-in user as carried in the session cookie."""

    user_id: str
    username: str
    display_name: str
    role: str
    business_lines: tuple[str, ...]
    jurisdictions: tuple[str, ...]

    @classmethod
    def from_model(cls, user: User) -> SessionUser:
        return cls(
            user_id=user.user_id,
            username=user.username,
            display_name=user.display_name,
            role=user.role,
            business_lines=tuple(user.business_lines or ()),
            jurisdictions=tuple(user.jurisdictions or ()),
        )

    @classmethod
    def from_session(cls, payload: dict) -> SessionUser:
        return cls(
            user_id=payload["user_id"],
            username=payload["username"],
            display_name=payload["display_name"],
            role=payload["role"],
            business_lines=tuple(payload.get("business_lines") or ()),
            jurisdictions=tuple(payload.get("jurisdictions") or ()),
        )

    def to_session(self) -> dict:
        return {
            "user_id": self.user_id,
            "username": self.username,
            "display_name": self.display_name,
            "role": self.role,
            "business_lines": list(self.business_lines),
            "jurisdictions": list(self.jurisdictions),
        }

    @property
    def is_team_lead(self) -> bool:
        return self.role == "team_lead"

    @property
    def initials(self) -> str:
        parts = [part for part in self.display_name.split() if part]
        if not parts:
            return self.username[:2].upper()
        if len(parts) == 1:
            return parts[0][:2].upper()
        return (parts[0][0] + parts[-1][0]).upper()

    @property
    def business_line_label(self) -> str:
        lines = list(self.business_lines)
        if not lines:
            return "No lines"
        if set(lines) >= set(ALL_BUSINESS_LINES):
            return "All lines"
        return ", ".join(line.title() for line in lines)

    @property
    def entitlement_label(self) -> str:
        """Nav subtitle, e.g. 'cs_agent · Retail · IN, EU'."""
        return f"{self.role} · {self.business_line_label} · {', '.join(self.jurisdictions)}"

    @property
    def first_name(self) -> str:
        return self.display_name.split(" ")[0] if self.display_name else self.username


class LoginRequired(Exception):
    """Raised when an unauthenticated request reaches a protected page."""

    def __init__(self, next_url: str | None = None) -> None:
        super().__init__("login required")
        self.next_url = next_url


def authenticate(db: Session, username: str, password: str) -> User | None:
    """Return the matching active user, or None when credentials are wrong."""
    if not username or not password:
        return None
    user = db.execute(
        select(User).where(User.username == username.strip().lower())
    ).scalar_one_or_none()
    if user is None or not user.is_active:
        return None
    if not verify_password(password, user.password_hash):
        return None
    return user


def start_session(request: Request, user: User) -> SessionUser:
    session_user = SessionUser.from_model(user)
    request.session.clear()
    request.session[SESSION_USER_KEY] = session_user.to_session()
    request.session[SESSION_LAST_SEEN_KEY] = clock.now().isoformat()
    request.session[SESSION_CSRF_KEY] = secrets.token_urlsafe(32)
    return session_user


def end_session(request: Request) -> None:
    request.session.clear()


def _parse_last_seen(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def session_expired(request: Request) -> bool:
    """True when the session has been idle for longer than the timeout."""
    last_seen = _parse_last_seen(request.session.get(SESSION_LAST_SEEN_KEY))
    if last_seen is None:
        return True
    return clock.now() - last_seen > IDLE_TIMEOUT


def current_user(request: Request, *, touch: bool = True) -> SessionUser | None:
    """Return the signed-in user, expiring the session when idle too long."""
    payload = request.session.get(SESSION_USER_KEY)
    if not isinstance(payload, dict):
        return None
    if session_expired(request):
        end_session(request)
        return None
    if touch:
        request.session[SESSION_LAST_SEEN_KEY] = clock.now().isoformat()
    try:
        return SessionUser.from_session(payload)
    except KeyError:
        end_session(request)
        return None


def require_user(request: Request) -> SessionUser:
    """FastAPI dependency: the signed-in user, or a redirect to /login."""
    user = current_user(request)
    if user is None:
        raise LoginRequired(next_url=request.url.path)
    return user


def csrf_token(request: Request) -> str:
    """Return the session CSRF token, minting one when absent."""
    token = request.session.get(SESSION_CSRF_KEY)
    if not isinstance(token, str) or not token:
        token = secrets.token_urlsafe(32)
        request.session[SESSION_CSRF_KEY] = token
    return token


def csrf_valid(request: Request, submitted: object) -> bool:
    expected = request.session.get(SESSION_CSRF_KEY)
    if not isinstance(expected, str) or not isinstance(submitted, str):
        return False
    return secrets.compare_digest(expected, submitted)
