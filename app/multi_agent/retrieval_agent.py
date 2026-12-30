"""Retrieval specialist: RAG evidence only (no single-agent planner)."""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from app.auth import SessionUser
from app.multi_agent.roster import REMITS
from app.multi_agent.state import Blackboard
from app.rag.query import understand_query
from app.rag.retrieve import retrieve as rag_retrieve


def run_retrieval(board: Blackboard, db: Session, user: SessionUser) -> dict[str, Any]:
    remit = REMITS["retrieval"]
    board.current_agent = "retrieval"
    plan = understand_query(board.goal)
    board.focus = plan.domain or board.focus
    chunks, trace = rag_retrieve(
        db, user, plan.retrieval_query or board.goal, top_k=3, domain=plan.domain or None
    )
    chunk_ids = [c.chunk_id for c in chunks]
    board.chunk_ids = chunk_ids
    board.chunks = [
        {
            "chunk_id": c.chunk_id,
            "policy_id": c.policy_id,
            "policy_version": c.policy_version,
            "body": c.body,
            "score": c.score,
            "rank": c.rank,
        }
        for c in chunks
    ]
    board.retrieval = trace.model_dump() if hasattr(trace, "model_dump") else dict(trace or {})
    board.retrieval["chunk_count"] = len(chunks)
    summary = f"Retrieved {len(chunk_ids)} chunk(s)."
    detail = (
        f"Top-k {len(chunks)} · {', '.join(chunk_ids) if chunk_ids else 'none'}"
    )
    board.append_agent(
        role="retrieval",
        label=remit.label,
        remit=remit.remit,
        summary=summary,
        detail=detail,
        tools_used=["rag_retrieve"],
        ok=True,
    )
    return {
        "goal": board.goal,
        "chunk_ids": board.chunk_ids,
        "chunks": board.chunks,
        "retrieval": board.retrieval,
        "producing_agent": "retrieval",
    }
