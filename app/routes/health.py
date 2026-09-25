"""Platform health and version endpoints."""

from __future__ import annotations

from pathlib import Path

import yaml
from fastapi import APIRouter, Request, Response, status

from app import __version__
from app.clock import format_clock_label, now
from app.config import get_settings
from app.db import database_reachable, migrations_current
from app.defects import active_defects

router = APIRouter(tags=["health"])


def _package_meta() -> dict:
    path = Path("package.yaml")
    if path.exists():
        return yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return {"name": "bankpolicy-copilot", "version": __version__}


@router.get("/healthz")
def healthz() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/readyz")
def readyz(response: Response) -> dict:
    settings = get_settings()
    db_ok = database_reachable()
    migrations_ok = migrations_current() if db_ok else False
    ready = db_ok and migrations_ok
    if not ready:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return {
        "status": "ready" if ready else "not_ready",
        "database": db_ok,
        "migrations_current": migrations_ok,
        "mode": settings.mode,
        "state": settings.state,
    }


@router.get("/version")
def version(request: Request) -> dict:
    settings = get_settings()
    meta = _package_meta()
    return {
        "name": meta.get("name", "bankpolicy-copilot"),
        "version": meta.get("version", __version__),
        "commit": "local",
        "mode": settings.mode,
        "state": settings.state,
        "active_training_defects": active_defects(),
        "clock": format_clock_label(),
        "fixed_now": settings.fixed_now,
        "business_now_utc": now().isoformat(),
        "request_id": getattr(request.state, "request_id", None),
    }
