"""Test case generator page (docs_2/testgen_plan.md, Part 2).

The generator itself is app.genai.testgen (Part 1); its API routes are app.routes.testgen
(POST /testgen/generate returns JSON, GET /testgen/runs/{id}.csv). This module shows the
page: the builder posts with fetch, then reloads /testgen?run=<id> so the thread, the
budget and the recent list are rendered on the server from the stored run.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.auth import SessionUser, require_user
from app.db import get_db
from app.genai import exercises as exercise_registry
from app.genai import testgen
from app.models import TestgenRun
from app.templating import render, url_for_path

router = APIRouter(include_in_schema=False)

RECENT = 10
#: Sentinels for turning Part 1's user_message() into a preview template for the page.
N_MARK = 987654
KINDS_MARK = "⁣KINDS⁣"
NOTE_MARK = "⁣NOTE⁣"

BLOCKED_MESSAGE = "Blocked before the model. Nothing was counted."


def available() -> bool:
    return testgen.available()


def trainee_summary(db: Session, user_ids: list[str]) -> list[dict[str, Any]]:
    """Per trainee: generations used / limit, blocked notes, last run (Lab usage)."""
    if not user_ids:
        return []
    stats = {
        r.user_id: r
        for r in db.execute(
            select(
                TestgenRun.user_id,
                func.count().filter(TestgenRun.status == "blocked").label("blocked"),
                func.max(TestgenRun.created_at).label("last_at"),
            )
            .where(TestgenRun.user_id.in_(user_ids))
            .group_by(TestgenRun.user_id)
        ).all()
    }
    out = []
    for uid in user_ids:
        s = stats.get(uid)
        out.append({"user_id": uid, **testgen.budget(db, uid), "blocked": int(s.blocked) if s else 0, "last_at": s.last_at if s else None})
    return out


def _title(exercise_id: str) -> str:
    ex = exercise_registry.get(exercise_id)
    return getattr(ex, "title", "") if ex else ""


def _spec_view(spec: testgen.Spec) -> dict[str, Any]:
    columns = testgen.csv_header(spec)
    blank = list(spec.blank)
    return {
        "id": spec.exercise_id,
        "title": _title(spec.exercise_id),
        "paste_tab": spec.paste_tab,
        "kind_label": spec.kind_label,
        "kinds": list(spec.kinds),
        "columns": columns,
        "blank": blank,
        "generated": [c for c in columns if c not in blank],
        "default_n": spec.default_n,
        "preview": testgen.user_message(spec, N_MARK, [KINDS_MARK], NOTE_MARK),
        "system": testgen.system_prompt(spec),
        "marks": {"n": str(N_MARK), "kinds": KINDS_MARK, "note": NOTE_MARK},
    }


def _run_view(run: TestgenRun) -> dict[str, Any]:
    payload = testgen.run_payload(run)
    spec = testgen.SPECS.get(run.exercise_id)
    return {
        **payload,
        "rows": [list(r) for r in (payload["rows"] or [])],
        "paste_tab": spec.paste_tab if spec else "",
        "tokens": int((run.prompt_tokens or 0) + (run.completion_tokens or 0)),
        "created_at": run.created_at,
    }


def _get_run(db: Session, user: SessionUser, run_id: str) -> TestgenRun | None:
    run = db.get(TestgenRun, run_id)
    if run is None or run.user_id != user.user_id:
        return None
    return run


def _selected(request: Request, db: Session, user: SessionUser, run: TestgenRun | None) -> str:
    wanted = request.query_params.get("exercise")
    if wanted in testgen.SPECS:
        return wanted
    if run is not None and run.exercise_id in testgen.SPECS:
        return run.exercise_id
    lab = testgen.selected_exercise(db, user.user_id)
    if lab in testgen.SPECS:
        return lab
    return next(iter(testgen.SPECS), "")


def render_page(request: Request, user: SessionUser, db: Session, *, run: TestgenRun | None = None, status_code: int = 200):
    specs = {sid: _spec_view(spec) for sid, spec in testgen.SPECS.items()}
    runs = list(reversed(testgen.recent(db, user.user_id, RECENT)))  # oldest first: the thread reads down
    if run is not None and all(r.id != run.id for r in runs):
        runs.append(run)
    budget = testgen.budget(db, user.user_id, user.role)
    limit = budget.get("limit") or None
    used = int(budget.get("used") or 0)
    return render(
        request,
        "testgen.html",
        user=user,
        active_nav="testgen",
        specs=specs,
        selected=_selected(request, db, user, run),
        thread=[_run_view(r) for r in runs],
        current_run=run.id if run is not None else None,
        budget={**budget, "limit": limit, "used": used, "pct": min(100, round(100 * used / limit)) if limit else 0},
        blocked_message=BLOCKED_MESSAGE,
        status_code=status_code,
    )


def _not_found(request: Request, user: SessionUser):
    return render(
        request,
        "not_found.html",
        user=user,
        active_nav="testgen",
        heading="Test case generator not available",
        message="The test case generator is not switched on for this course.",
        back_label="Back to the dashboard",
        back_href=url_for_path("/dashboard"),
        status_code=404,
    )


@router.get("/testgen")
def testgen_home(
    request: Request,
    run: str | None = None,
    user: SessionUser = Depends(require_user),
    db: Session = Depends(get_db),
):
    if not available():
        return _not_found(request, user)
    return render_page(request, user, db, run=_get_run(db, user, run) if run else None)
