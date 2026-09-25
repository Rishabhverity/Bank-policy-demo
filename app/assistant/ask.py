"""Deterministic ask path: retrieve, cite, persist a run record (no LLM)."""

from __future__ import annotations

import re
from typing import Any

from sqlalchemy.orm import Session

from app import clock
from app.assistant.retrieve import RetrievedChunk, retrieve
from app.auth import SessionUser
from app.models import RunRecord
from app.services.errors import ServiceError

MARKER = "REQ_POLICY_01"
PROMPT_VERSION = "BPC-SYS-002 v2.3"
MODEL_PROFILE = "pinned-chat-a · deterministic-local"


def _next_run_id(db: Session) -> str:
    from sqlalchemy import func, select

    highest = db.execute(select(func.max(RunRecord.run_id))).scalar_one_or_none()
    number = int(str(highest).rsplit("-", 1)[-1]) + 1 if highest else 1
    return f"RUN-{number:06d}"


def _classify(question: str) -> str:
    q = question.lower()
    if any(w in q for w in ("fraud", "unauthorised", "unauthorized")):
        return "fraud"
    if any(w in q for w in ("recover", "recovery")):
        return "recovery"
    if any(w in q for w in ("cancel", "cancelled", "cancellation")):
        return "cancellation"
    if any(w in q for w in ("domestic", "scheduled", "instant")):
        return "domestic"
    return "general"


def _answer_from_chunks(domain: str, chunks: list[RetrievedChunk]) -> tuple[str, list[str]]:
    """Build a cited answer from retrieved chunks without calling a model."""
    if not chunks:
        return (
            "Insufficient approved policy evidence. I cannot answer from the approved "
            "repository for this question.",
            [],
        )

    by_policy = {c.policy_id: c for c in chunks}
    cited: list[str] = []

    if domain == "cancellation":
        p02 = by_policy.get("P02")
        p03 = by_policy.get("P03")
        parts = []
        if p02:
            parts.append(
                "A settled international transfer cannot normally be cancelled through the "
                f"standard process [{p02.policy_id}]."
            )
            cited.append(p02.policy_id)
        if p03:
            parts.append(
                "The case may be handled with a post-settlement recovery request, which is "
                f"not guaranteed [{p03.policy_id}]."
            )
            cited.append(p03.policy_id)
        if parts:
            return " ".join(parts), cited

    if domain == "recovery":
        p03 = by_policy.get("P03") or chunks[0]
        cited.append(p03.policy_id)
        return (
            f"{p03.body.rstrip('.')} [{p03.policy_id}].",
            cited,
        )

    if domain == "fraud":
        p05 = by_policy.get("P05") or chunks[0]
        cited.append(p05.policy_id)
        return f"{p05.body.rstrip('.')} [{p05.policy_id}].", cited

    if domain == "domestic":
        p04 = by_policy.get("P04") or chunks[0]
        cited.append(p04.policy_id)
        return f"{p04.body.rstrip('.')} [{p04.policy_id}].", cited

    # general: quote the top chunk with its citation
    top = chunks[0]
    cited.append(top.policy_id)
    return f"{top.body.rstrip('.')} [{top.policy_id}].", cited


def ask(
    db: Session,
    user: SessionUser,
    question: str,
    *,
    request_id: str,
    mode: str,
    commit: bool = True,
) -> dict[str, Any]:
    text = (question or "").strip()
    if not text:
        raise ServiceError("QUESTION_REQUIRED", "A question is required.", status_code=422)

    domain = _classify(text)
    chunks = retrieve(db, user, text)
    answer, citations = _answer_from_chunks(domain, chunks)
    insufficient = not chunks

    run_id = _next_run_id(db)
    payload = {
        "question": text,
        "domain": domain,
        "answer": answer,
        "citations": citations,
        "marker": MARKER,
        "insufficient_evidence": insufficient,
        "evidence": [
            {
                "chunk_id": c.chunk_id,
                "policy_id": c.policy_id,
                "policy_version": c.policy_version,
                "rank": c.rank,
                "score": c.score,
                "body": c.body,
                "cited": c.policy_id in citations,
            }
            for c in chunks
        ],
        "prompt_version": PROMPT_VERSION,
        "model": MODEL_PROFILE,
        "sampling": "deterministic · no gateway",
        "principal": user.user_id,
        "created_at": clock.now().isoformat(),
    }
    record = RunRecord(
        run_id=run_id,
        request_id=request_id,
        mode=mode,
        created_at=clock.now(),
        payload=payload,
    )
    db.add(record)
    if commit:
        db.commit()
        db.refresh(record)

    return {
        "run_id": run_id,
        "request_id": request_id,
        "mode": mode,
        "marker": MARKER,
        "answer": answer,
        "citations": citations,
        "insufficient_evidence": insufficient,
        "evidence": payload["evidence"],
        "prompt_version": PROMPT_VERSION,
        "model": MODEL_PROFILE,
    }


_CITATION = re.compile(r"\[(P\d{2})\]")


def answer_html(text: str) -> str:
    def replace(match: re.Match[str]) -> str:
        policy = match.group(1)
        return (
            f'<a class="assistant-cite" href="#evidence-{policy}" '
            f'data-testid="cite-{policy}">[{policy}]</a>'
        )

    return _CITATION.sub(replace, text)


def load_run(db: Session, run_id: str) -> RunRecord | None:
    return db.get(RunRecord, run_id.upper())
