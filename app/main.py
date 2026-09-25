"""FastAPI application entrypoint."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware
from starlette.requests import Request
from starlette.responses import Response

from app import __version__
from app.api.errors import register_exception_handlers
from app.api.router import api_router
from app.auth import LoginRequired
from app.config import get_settings
from app.middleware import RequestIdMiddleware
from app.routes import (
    assistant,
    audit,
    cases,
    customers,
    health,
    notifications,
    pages,
    policies,
    transfers,
)
from app.templating import url_for_path

SESSION_COOKIE = "bp_session"

logger = logging.getLogger("bankpolicy")


def _configure_logging() -> None:
    settings = get_settings()
    logging.basicConfig(
        level=settings.log_level.upper(),
        format='{"level":"%(levelname)s","logger":"%(name)s","message":"%(message)s"}',
    )


def _run_migrations_if_configured() -> None:
    settings = get_settings()
    if not settings.auto_migrate:
        return
    from alembic import command
    from alembic.config import Config

    from app.db import ensure_schema

    ensure_schema()
    alembic_cfg = Config("alembic.ini")
    alembic_cfg.set_main_option("sqlalchemy.url", settings.database_url)
    command.upgrade(alembic_cfg, "head")
    logger.info("migrations applied to head")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    _configure_logging()
    settings = get_settings()
    logger.info("starting bankpolicy-copilot mode=%s", settings.mode)
    _run_migrations_if_configured()
    yield


def create_app() -> FastAPI:
    settings = get_settings()
    application = FastAPI(
        title="BankPolicy Copilot",
        version=__version__,
        lifespan=lifespan,
        docs_url="/api/docs",
        redoc_url=None,
        openapi_url="/api/openapi.json",
    )
    application.add_middleware(RequestIdMiddleware)
    application.add_middleware(
        SessionMiddleware,
        secret_key=settings.secret_key,
        session_cookie=SESSION_COOKIE,
        same_site="lax",
        https_only=False,
        max_age=None,
    )

    async def _login_required(request: Request, exc: Exception) -> Response:
        return RedirectResponse(url_for_path("/login"), status_code=302)

    application.add_exception_handler(LoginRequired, _login_required)
    register_exception_handlers(application)

    application.include_router(api_router)
    application.include_router(health.router)
    application.include_router(pages.router)
    application.include_router(customers.router)
    application.include_router(transfers.router)
    application.include_router(cases.router)
    application.include_router(notifications.router)
    application.include_router(policies.router)
    application.include_router(audit.router)
    application.include_router(assistant.router)

    static_dir = Path("static")
    if static_dir.exists():
        application.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

    return application


app = create_app()
