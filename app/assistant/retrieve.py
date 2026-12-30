"""Policy-chunk retrieval — thin wrapper over the RAG retriever."""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.auth import SessionUser
from app.rag.retrieve import RetrievedChunk
from app.rag.retrieve import retrieve as rag_retrieve

__all__ = ["RetrievedChunk", "retrieve"]


def retrieve(
    db: Session,
    user: SessionUser,
    question: str,
    *,
    top_k: int | None = None,
    policy_id: str | None = None,
) -> list[RetrievedChunk]:
    chunks, _trace = rag_retrieve(
        db, user, question, top_k=top_k, policy_id=policy_id
    )
    return chunks
