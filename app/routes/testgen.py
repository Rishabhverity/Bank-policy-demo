"""Test case generator API: generate and CSV. The page itself is app.routes.testgen_page."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.auth import SessionUser, csrf_valid, require_user
from app.db import get_db
from app.genai import testgen
from app.models import TestgenRun
from app.services.errors import ServiceError

router = APIRouter(include_in_schema=False)

STALE_FORM = "That form expired. Please try again."


def _guard() -> None:
    if not testgen.available():
        raise HTTPException(status_code=404, detail="Not found")


def _error(exc: ServiceError, db: Session, user: SessionUser) -> JSONResponse:
    return JSONResponse(
        status_code=exc.status_code,
        content={
            "error": {"code": exc.code, "message": exc.message},
            "budget": testgen.budget(db, user.user_id, user.role),
        },
    )


@router.post("/testgen/generate")
async def testgen_generate(
    request: Request,
    user: SessionUser = Depends(require_user),
    db: Session = Depends(get_db),
):
    _guard()
    form = await request.form()
    if not csrf_valid(request, form.get("csrf_token")):
        return JSONResponse(status_code=400, content={"error": {"code": "CSRF_INVALID", "message": STALE_FORM}})
    kinds = form.getlist("kinds")
    if not kinds and form.get("kinds"):
        kinds = [str(form.get("kinds"))]
    try:
        result = await run_in_threadpool(
            testgen.generate,
            db,
            user,
            str(form.get("exercise_id") or form.get("exercise") or ""),
            form.get("n") if form.get("n") is not None else form.get("how_many"),
            kinds,
            str(form.get("note") or ""),
            getattr(request.state, "request_id", "-"),
        )
    except ServiceError as exc:
        db.rollback()
        return _error(exc, db, user)
    status = 400 if result["run"]["status"] == "blocked" else 200
    return JSONResponse(status_code=status, content=result)


@router.get("/testgen/runs/{run_id}.csv")
def testgen_csv(
    run_id: str,
    user: SessionUser = Depends(require_user),
    db: Session = Depends(get_db),
):
    _guard()
    run = db.get(TestgenRun, run_id)
    if run is None or (run.user_id != user.user_id and not user.is_team_lead):
        raise HTTPException(status_code=404, detail="Not found")
    body = testgen.csv_for(run)
    return Response(
        content=body,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="testgen-{run.id}.csv"'},
    )
