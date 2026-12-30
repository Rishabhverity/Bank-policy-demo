"""Training Lab API: the same controls and evidence as /lab, for scripted exercises."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.api.deps import require_api_user
from app.api.errors import error_response
from app.assistant.modes import assistant_allowed, current_mode
from app.auth import SessionUser
from app.db import get_db
from app.genai import corpus as corpus_store
from app.genai import evaluation, faults, index_views, workspace
from app.models import User

router = APIRouter(tags=["lab"], prefix="/lab")


class WorkspaceBody(BaseModel):
    corpus_id: str | None = None
    faults: list[str] | None = None
    overrides: dict[str, Any] | None = None
    user_id: str | None = None  # trainer only: another participant's workspace


def _fence(request: Request):
    if assistant_allowed():
        return None
    return error_response(
        request,
        code="MODE_FENCE",
        message=f"Lab endpoints require rag, agent or multi_agent mode. Current mode is {current_mode()}.",
        status_code=404,
    )


def _target(db: Session, user: SessionUser, user_id: str | None) -> SessionUser:
    if user_id and user.is_team_lead and user_id != user.user_id:
        row = db.get(User, user_id)
        if row is not None:
            return SessionUser.from_model(row)
    return user


def _workspace_view(db: Session, target: SessionUser) -> dict[str, Any]:
    ctx = workspace.build_context(db, target)
    return {"user_id": target.user_id, **ctx.record()}


@router.get("/workspace")
def get_workspace(
    request: Request,
    user_id: str | None = None,
    user: SessionUser = Depends(require_api_user),
    db: Session = Depends(get_db),
):
    fenced = _fence(request)
    if fenced is not None:
        return fenced
    return _workspace_view(db, _target(db, user, user_id))


@router.put("/workspace")
def put_workspace(
    request: Request,
    body: WorkspaceBody,
    user: SessionUser = Depends(require_api_user),
    db: Session = Depends(get_db),
):
    fenced = _fence(request)
    if fenced is not None:
        return fenced
    target = _target(db, user, body.user_id)
    try:
        overrides = workspace.parse_overrides(body.overrides) if body.overrides is not None else None
        workspace.save_workspace(db, user, target.user_id, corpus_id=body.corpus_id, faults=body.faults, overrides=overrides)
    except ValueError as exc:
        return error_response(request, code="VALIDATION_ERROR", message=str(exc), status_code=422)
    return _workspace_view(db, target)


@router.delete("/workspace")
def reset_workspace(
    request: Request,
    user_id: str | None = None,
    user: SessionUser = Depends(require_api_user),
    db: Session = Depends(get_db),
):
    fenced = _fence(request)
    if fenced is not None:
        return fenced
    target = _target(db, user, user_id)
    workspace.reset_workspace(db, user, target.user_id)
    return _workspace_view(db, target)


@router.get("/faults")
def list_faults(request: Request, user: SessionUser = Depends(require_api_user)):
    fenced = _fence(request)
    if fenced is not None:
        return fenced
    return [
        {"fault_id": f.fault_id, "surface": f.surface, "sheet": f.sheet, "layer": f.layer, "title": f.title, "effect": f.effect}
        for group in faults.by_sheet().values()
        for f in group
    ]


@router.get("/corpora")
def list_corpora(request: Request, user: SessionUser = Depends(require_api_user)):
    fenced = _fence(request)
    if fenced is not None:
        return fenced
    return [{"corpus_id": cid, **corpus_store.pack_info(cid)} for cid in corpus_store.corpus_ids()]


@router.get("/corpora/{corpus_id}/chunks")
def corpus_chunks(
    request: Request,
    corpus_id: str,
    user: SessionUser = Depends(require_api_user),
    db: Session = Depends(get_db),
):
    fenced = _fence(request)
    if fenced is not None:
        return fenced
    if corpus_id not in corpus_store.corpus_ids():
        return error_response(request, code="NOT_FOUND", message=f"Corpus {corpus_id} was not found.", status_code=404)
    rows = []
    for chunk in index_views.chunks(db, corpus_id):
        ok, reason = index_views.fr13_verdict(chunk)
        rows.append(
            {
                "chunk_id": chunk.chunk_id,
                "doc_id": chunk.doc_id,
                "policy_id": chunk.policy_id,
                "policy_version": chunk.policy_version,
                "section": chunk.section,
                "text": chunk.body,
                "token_count": chunk.token_count,
                "char_start": chunk.char_start,
                "char_end": chunk.char_end,
                "structures": chunk.structures,
                "structure_intact": chunk.structure_intact,
                "continuation_prev": chunk.continuation_prev,
                "continuation_next": chunk.continuation_next,
                "metadata_raw": (chunk.metadata_json or {}).get("manifest"),
                "effective_from": chunk.effective_from.isoformat() if chunk.effective_from else None,
                "effective_to": chunk.effective_to.isoformat() if chunk.effective_to else None,
                "approval_status": chunk.approval_status,
                "audience": chunk.audience,
                "business_lines": chunk.business_lines,
                "jurisdictions": chunk.jurisdictions,
                "revision": chunk.revision,
                "fr13_pass": ok,
                "fr13_reason": reason,
            }
        )
    return rows


@router.get("/corpora/{corpus_id}/reconciliation")
def corpus_reconciliation(
    request: Request,
    corpus_id: str,
    user: SessionUser = Depends(require_api_user),
    db: Session = Depends(get_db),
):
    fenced = _fence(request)
    if fenced is not None:
        return fenced
    if corpus_id not in corpus_store.corpus_ids():
        return error_response(request, code="NOT_FOUND", message=f"Corpus {corpus_id} was not found.", status_code=404)
    result = index_views.reconciliation(db, corpus_id)
    run = result.pop("ingestion")
    result["ingestion_id"] = run.ingestion_id if run else None
    result["metadata"] = index_views.metadata_view(db, corpus_id)
    return result


@router.get("/usage")
def usage(
    request: Request,
    date_from: str | None = None,
    date_to: str | None = None,
    user_id: str | None = None,
    detail: bool = False,
    user: SessionUser = Depends(require_api_user),
    db: Session = Depends(get_db),
):
    """Model tokens per candidate (billing). Dates are inclusive, YYYY-MM-DD in the display
    timezone; default today. Team leads may query anyone; others get only their own."""
    from app.genai import metering, usage_report

    try:
        start, end, label = usage_report.window(date_from, date_to)
    except ValueError:
        return error_response(request, code="VALIDATION_ERROR", message="Dates must be YYYY-MM-DD.", status_code=422)
    scope = (user_id or None) if user.is_team_lead else user.user_id
    body: dict[str, Any] = {
        "period": label,
        "from_utc": start.isoformat(),
        "to_utc_exclusive": end.isoformat(),
        "rate_card": metering.get_settings().rate_card,
        "currency": metering.get_settings().billing_currency,
        "prices_per_1k": {
            "input": metering.get_settings().price_in_per_1k,
            "output": metering.get_settings().price_out_per_1k,
            "embedding": metering.get_settings().embed_price_per_1k,
        },
        "candidates": metering.summary(db, start=start, end=end, user_id=scope),
        "by_purpose": metering.by_purpose(db, start=start, end=end, user_id=scope),
    }
    if scope:
        body["quota"] = metering.quota_status(scope, db)
    if detail:
        body["calls"] = [
            {c: getattr(r, c) for c in usage_report.CALL_COLUMNS} for r in metering.rows(db, start=start, end=end, user_id=scope, limit=5000)
        ]
    return body


@router.get("/retrieval/eval")
def retrieval_eval(
    request: Request,
    user: SessionUser = Depends(require_api_user),
    db: Session = Depends(get_db),
):
    """hit@1/3/5 and MRR on the labelled set for the caller's current workspace."""
    fenced = _fence(request)
    if fenced is not None:
        return fenced
    return evaluation.retrieval_eval(db, workspace.build_context(db, user))
