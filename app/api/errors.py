"""API error shape and FastAPI exception handlers."""

from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.services.errors import ServiceError


def error_body(
    request: Request,
    *,
    code: str,
    message: str,
    policy_refs: list[str] | None = None,
) -> dict:
    return {
        "error": {
            "code": code,
            "message": message,
            "policy_refs": list(policy_refs or []),
            "request_id": getattr(request.state, "request_id", "-"),
        }
    }


def error_response(
    request: Request,
    *,
    code: str,
    message: str,
    status_code: int,
    policy_refs: list[str] | None = None,
) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content=error_body(request, code=code, message=message, policy_refs=policy_refs),
    )


def register_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(ServiceError)
    async def _service_error(request: Request, exc: ServiceError) -> JSONResponse:
        # Keep HTML screens on their own refuse paths; this shape is for /api and JSON clients.
        return error_response(
            request,
            code=exc.code,
            message=exc.message,
            status_code=exc.status_code,
            policy_refs=exc.policy_refs,
        )
