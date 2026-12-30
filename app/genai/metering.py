"""Model usage metering for billing: every chat and embedding call, per candidate.

The gateway records each attempt — including retries and failed calls — at the single
point every model call passes through, so no feature can bypass the meter. Callers
declare who a call is billed to with `scope(...)`; an outer scope keeps ownership, so
a background job, a probe's synthetic second session or a trainer-launched pack is
billed to the person who started it. Rows are written in their own transaction, so a
run that later fails or rolls back still leaves its usage behind.

Token counts come from the provider's `usage` field. When a provider does not report
usage, the call is metered with the application's estimate and marked `estimated`.
Times are real wall-clock time (`clock.wall_now`), not the frozen business clock.

A failed attempt is billed for what it consumed. If the request reached the model and
then failed (a read timeout, a dropped stream, an unreadable response), the prompt
and any output streamed so far are billed (`failed-estimated`, or `failed-provider`
when usage was reported). If it never reached the model, or the provider refused it
with an HTTP error before generating, it is recorded at zero tokens (`failed`).

Quotas (`BP_QUOTA_TOKENS_PER_DAY`, `BP_QUOTA_TOKENS_TOTAL`, per-person overrides from
`bp quota`) are checked when a candidate starts work and again before every model
call. The check is made before a call, so the call that crosses the line completes.
"""

from __future__ import annotations

import logging
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime
from decimal import Decimal
from typing import Any, Iterator

from sqlalchemy import func, select

from app import clock
from app.config import get_settings
from app.services.errors import ServiceError

logger = logging.getLogger("bankpolicy.metering")

UNATTRIBUTED = "UNATTRIBUTED"
SYSTEM = "SYSTEM"
QUOTA_KEY = "quota:"
_scope: ContextVar[dict[str, Any] | None] = ContextVar("metering_scope", default=None)


@contextmanager
def scope(
    *, user_id: str | None = None, request_id: str | None = None, run_id: str | None = None, purpose: str | None = None, enforce: bool = True
) -> Iterator[dict[str, Any]]:
    """Attribute model calls made inside this block. The outermost user_id wins.

    The scope that first names a candidate also checks their quota, so work that
    would go over it is refused before it starts (QUOTA_EXCEEDED, HTTP 429)."""
    outer = _scope.get() or {}
    if enforce and user_id and not outer.get("user_id"):
        ensure_quota(user_id)
    merged = {**outer, **{k: v for k, v in {"user_id": user_id, "request_id": request_id, "run_id": run_id, "purpose": purpose}.items() if v}}
    if outer.get("user_id"):
        merged["user_id"] = outer["user_id"]
    token = _scope.set(merged)
    try:
        yield merged
    finally:
        _scope.reset(token)


def current() -> dict[str, Any]:
    return dict(_scope.get() or {})


def cost(prompt_tokens: int, completion_tokens: int, call_type: str = "chat") -> Decimal:
    s = get_settings()
    price_in = s.embed_price_per_1k if call_type == "embedding" else s.price_in_per_1k
    value = Decimal(str(price_in)) * prompt_tokens / 1000 + Decimal(str(s.price_out_per_1k)) * completion_tokens / 1000
    return value.quantize(Decimal("0.00000001"))


def record(
    *,
    call_type: str,
    provider: str,
    model: str,
    prompt_tokens: int | None,
    completion_tokens: int | None,
    estimated_prompt: int,
    estimated_completion: int,
    status: str,
    attempt: int = 1,
    latency_ms: float | None = None,
    detail: str | None = None,
    source: str | None = None,
) -> None:
    """Write one usage row. Never raises into the caller: a metering failure is logged
    loudly, because a lost row is lost revenue, but it must not break the participant."""
    from app.db import get_session_factory
    from app.models import LlmUsage

    ctx = current()
    reported = prompt_tokens is not None
    pt = int(prompt_tokens if reported else estimated_prompt)
    ct = int(completion_tokens if completion_tokens is not None else (estimated_completion if status == "ok" else 0))
    row = LlmUsage(
        at=clock.wall_now(),
        business_at=clock.now(),
        user_id=ctx.get("user_id") or UNATTRIBUTED,
        run_id=ctx.get("run_id"),
        request_id=(ctx.get("request_id") or "")[:64] or None,
        purpose=(ctx.get("purpose") or "unspecified")[:48],
        call_type=call_type,
        provider=provider[:32],
        model=model[:128],
        attempt=attempt,
        status=status,
        prompt_tokens=pt,
        completion_tokens=ct,
        total_tokens=pt + ct,
        usage_source=source or ("provider" if reported else "estimated"),
        latency_ms=latency_ms,
        cost=cost(pt, ct, call_type),
        currency=get_settings().billing_currency[:8],
        rate_card=get_settings().rate_card,
        detail=(detail or None) and detail[:256],
    )
    session = get_session_factory()()
    try:
        session.add(row)
        session.commit()
    except Exception:  # pragma: no cover - logged, never raised
        session.rollback()
        logger.exception("METERING FAILURE: usage row not written %s", {k: getattr(row, k) for k in ("user_id", "run_id", "purpose", "model", "total_tokens")})
    finally:
        session.close()


# ---------------------------------------------------------------------- quotas


def _exempt(db, user_id: str) -> bool:
    from app.models import User

    from app.genai.readiness import READINESS_USER

    if user_id in (SYSTEM, UNATTRIBUTED, READINESS_USER):  # platform overhead, not a candidate
        return True
    user = db.get(User, user_id)
    return user is not None and user.role in get_settings().quota_exempt


def limits(db, user_id: str) -> dict[str, Any]:
    """Effective limits for one person: a `bp quota` override, else the environment."""
    from app.models import LabSetting

    s = get_settings()
    override = db.get(LabSetting, f"{QUOTA_KEY}{user_id}")
    value = dict(override.value) if override is not None else {}
    return {
        "daily": int(value.get("daily", s.quota_tokens_per_day) or 0),
        "total": int(value.get("total", s.quota_tokens_total) or 0),
        "source": "override" if override is not None else "environment",
        "exempt": _exempt(db, user_id),
    }


def _used(db, user_id: str, since: datetime | None = None) -> int:
    from app.models import LlmUsage

    stmt = select(func.coalesce(func.sum(LlmUsage.total_tokens), 0)).where(LlmUsage.user_id == user_id)
    if since is not None:
        stmt = stmt.where(LlmUsage.at >= since)
    return int(db.execute(stmt).scalar_one())


def quota_status(user_id: str, db=None) -> dict[str, Any]:
    """Limits, usage today and in total, and which limit (if any) is reached."""
    from app.db import get_session_factory
    from app.genai.usage_report import window

    own = db is None
    db = db or get_session_factory()()
    try:
        lim = limits(db, user_id)
        status: dict[str, Any] = {"user_id": user_id, **lim, "daily_used": None, "total_used": None, "exceeded": None}
        if lim["exempt"] or not (lim["daily"] or lim["total"]):
            return status
        if lim["daily"]:
            start, _, _ = window(None, None)
            status["daily_used"] = _used(db, user_id, start)
            if status["daily_used"] >= lim["daily"]:
                status["exceeded"] = "daily"
        if lim["total"]:
            status["total_used"] = _used(db, user_id)
            if status["total_used"] >= lim["total"] and not status["exceeded"]:
                status["exceeded"] = "total"
        return status
    finally:
        if own:
            db.close()


def quota_message(status: dict[str, Any]) -> str:
    if status["exceeded"] == "daily":
        return (
            f"Your model token quota for today is used up ({status['daily_used']:,} of {status['daily']:,} tokens). "
            "It resets at midnight; ask your trainer if you need more."
        )
    return f"Your model token quota is used up ({status['total_used']:,} of {status['total']:,} tokens). Ask your trainer if you need more."


def ensure_quota(user_id: str) -> None:
    status = quota_status(user_id)
    if status["exceeded"]:
        raise ServiceError("QUOTA_EXCEEDED", quota_message(status), status_code=429)


def set_quota(db, user_id: str, *, daily: int | None, total: int | None, by: str) -> None:
    """Per-person override; None for both removes the override."""
    from app.models import LabSetting

    key = f"{QUOTA_KEY}{user_id}"
    row = db.get(LabSetting, key)
    if daily is None and total is None:
        if row is not None:
            db.delete(row)
        db.commit()
        return
    value = {k: v for k, v in {"daily": daily, "total": total}.items() if v is not None}
    if row is None:
        db.add(LabSetting(key=key, value=value, updated_at=clock.wall_now(), updated_by=by))
    else:
        row.value, row.updated_at, row.updated_by = value, clock.wall_now(), by
    db.commit()


# ------------------------------------------------------------------- reporting


def summary(db, *, start: datetime | None = None, end: datetime | None = None, user_id: str | None = None) -> list[dict[str, Any]]:
    """Totals per user over a wall-clock window."""
    from app.models import LlmUsage, User

    stmt = select(
        LlmUsage.user_id,
        func.count().label("calls"),
        func.sum(LlmUsage.prompt_tokens).label("prompt_tokens"),
        func.sum(LlmUsage.completion_tokens).label("completion_tokens"),
        func.sum(LlmUsage.total_tokens).label("total_tokens"),
        func.sum(LlmUsage.cost).label("cost"),
        LlmUsage.currency,
        func.count().filter(LlmUsage.usage_source.in_(("estimated", "failed-estimated"))).label("estimated_calls"),
        func.count().filter(LlmUsage.status != "ok").label("failed_calls"),
        func.min(LlmUsage.at).label("first_at"),
        func.max(LlmUsage.at).label("last_at"),
    ).group_by(LlmUsage.user_id, LlmUsage.currency).order_by(LlmUsage.user_id, LlmUsage.currency)
    stmt = _window(stmt, start, end, user_id)
    names = {u.user_id: (u.username, u.display_name) for u in db.execute(select(User)).scalars()}
    out = []
    for row in db.execute(stmt):
        username, display = names.get(row.user_id, (row.user_id, row.user_id))
        out.append(
            {
                "user_id": row.user_id,
                "username": username,
                "display_name": display,
                "calls": row.calls,
                "prompt_tokens": int(row.prompt_tokens or 0),
                "completion_tokens": int(row.completion_tokens or 0),
                "total_tokens": int(row.total_tokens or 0),
                "cost": float(row.cost or 0),
                "currency": row.currency,
                "estimated_calls": row.estimated_calls,
                "failed_calls": row.failed_calls,
                "first_at": row.first_at,
                "last_at": row.last_at,
            }
        )
    return out


def by_purpose(db, *, start: datetime | None = None, end: datetime | None = None, user_id: str | None = None) -> list[dict[str, Any]]:
    from app.models import LlmUsage

    stmt = select(
        LlmUsage.purpose,
        LlmUsage.call_type,
        LlmUsage.model,
        func.count().label("calls"),
        func.sum(LlmUsage.total_tokens).label("total_tokens"),
        func.sum(LlmUsage.cost).label("cost"),
        LlmUsage.currency,
    ).group_by(LlmUsage.purpose, LlmUsage.call_type, LlmUsage.model, LlmUsage.currency).order_by(func.sum(LlmUsage.total_tokens).desc())
    stmt = _window(stmt, start, end, user_id)
    return [
        {"purpose": r.purpose, "call_type": r.call_type, "model": r.model, "calls": r.calls, "total_tokens": int(r.total_tokens or 0), "cost": float(r.cost or 0), "currency": r.currency}
        for r in db.execute(stmt)
    ]


def rows(db, *, start: datetime | None = None, end: datetime | None = None, user_id: str | None = None, limit: int | None = None):
    from app.models import LlmUsage

    stmt = select(LlmUsage).order_by(LlmUsage.at, LlmUsage.id)
    stmt = _window(stmt, start, end, user_id)
    if limit:
        stmt = stmt.limit(limit)
    return list(db.execute(stmt).scalars())


def _window(stmt, start, end, user_id):
    from app.models import LlmUsage

    if start is not None:
        stmt = stmt.where(LlmUsage.at >= start)
    if end is not None:
        stmt = stmt.where(LlmUsage.at < end)
    if user_id:
        stmt = stmt.where(LlmUsage.user_id == user_id)
    return stmt
