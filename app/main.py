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
    lab,
    lab_eval,
    testgen,
    notifications,
    pages,
    policies,
    transfers,
)
from app.routes import testgen_page  # test case generator page (Part 2)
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
    logger.info("starting bankpolicy-copilot mode=%s environment=%s", settings.mode, settings.environment)
    _refuse_unsafe_production(settings)
    _run_migrations_if_configured()
    if settings.mode != "conventional":
        try:
            from app.genai import jobs

            jobs.mark_interrupted()
        except Exception:  # the database may not be migrated yet; /readyz reports that
            logger.exception("could not check for interrupted background jobs")
    yield


DEV_SECRET_KEYS = {"dev-secret-change-me", "change-me", "secret", ""}


def unsafe_production_settings(settings) -> list[str]:
    """Settings a deployment must not run with (docs/DEPLOYMENT.md)."""
    if settings.environment != "production":
        return []
    problems = []
    if settings.secret_key in DEV_SECRET_KEYS or len(settings.secret_key) < 32:
        problems.append("BP_SECRET_KEY is a development value or shorter than 32 characters")
    if settings.mode != "conventional" and settings.llm_provider == "stub":
        problems.append("BP_LLM_PROVIDER=stub: the test model would answer participants and be billed")
    if settings.passwords == "sandbox":
        problems.append("BP_PASSWORDS=sandbox: every account would share the README password")
    if settings.eval_runner_url and (len(settings.eval_runner_secret) < 16 or "change-me" in settings.eval_runner_secret):
        problems.append("BP_EVAL_RUNNER_URL is set but BP_EVAL_RUNNER_SECRET is a development value or shorter than 16 characters")
    if settings.fixed_now is None:
        problems.append("BP_FIXED_NOW is empty: the exercises are written for the fixed course clock")
    return problems


def _refuse_unsafe_production(settings) -> None:
    problems = unsafe_production_settings(settings)
    if problems:
        for problem in problems:
            logger.critical("refusing to start in production: %s", problem)
        raise RuntimeError("unsafe production settings: " + "; ".join(problems))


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
        # Behind the HTTPS reverse proxy in production, the cookie is never sent in clear.
        https_only=settings.environment == "production",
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
    application.include_router(lab.router)
    application.include_router(lab_eval.router)
    application.include_router(testgen.router)
    application.include_router(testgen_page.router)

    static_dir = Path("static")
    if static_dir.exists():
        application.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

    return application


app = create_app()
