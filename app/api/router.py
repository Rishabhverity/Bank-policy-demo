"""Assemble and mount the /api/v1 router."""

from __future__ import annotations

from fastapi import APIRouter

from app.api import assistant, audit, auth, cases, customers, evaluation, lab, notifications, policies, transfers

api_router = APIRouter(prefix="/api/v1")
api_router.include_router(auth.router)
api_router.include_router(customers.router)
api_router.include_router(transfers.router)
api_router.include_router(cases.router)
api_router.include_router(notifications.router)
api_router.include_router(policies.router)
api_router.include_router(audit.router)
api_router.include_router(assistant.router)
api_router.include_router(lab.router)
api_router.include_router(evaluation.llm_router)
api_router.include_router(evaluation.eval_router)
