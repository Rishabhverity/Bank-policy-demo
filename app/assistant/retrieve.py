"""Deterministic policy-chunk retrieval (no embeddings / no egress)."""

from __future__ import annotations

import re
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth import SessionUser
from app.models import Chunk
from app.rules import policy_version_in_scope
from app.models import PolicyVersion

_TOKEN = re.compile(r"[a-z0-9]+")

DEFAULT_TOP_K = 5

STOPWORDS = frozenset(
    {
        "a",
        "an",
        "the",
        "is",
        "are",
        "was",
        "were",
        "be",
        "to",
        "of",
        "and",
        "or",
        "for",
        "in",
        "on",
        "it",
        "this",
        "that",
        "can",
        "still",
        "may",
        "with",
        "from",
        "customer",
        "sent",
        "shows",
        "yesterday",
    }
)


@dataclass(frozen=True)
class RetrievedChunk:
    chunk_id: str
    policy_id: str
    policy_version: str
    body: str
    rank: int
    score: float


def _tokens(text: str) -> set[str]:
    return {tok for tok in _TOKEN.findall(text.lower()) if tok not in STOPWORDS and len(tok) > 1}


def _score(question_tokens: set[str], body: str, policy_id: str) -> float:
    body_tokens = _tokens(body)
    if not question_tokens:
        return 0.0
    overlap = len(question_tokens & body_tokens)
    policy_boost = 2.0 if policy_id.lower() in question_tokens else 0.0
    # Prefer cancellation / settlement language for cancel questions.
    topic_boost = 0.0
    joined = " ".join(question_tokens)
    if "cancel" in joined or "cancelled" in joined:
        if any(w in body.lower() for w in ("cancel", "settlement", "settled")):
            topic_boost += 3.0
    if "recover" in joined or "recovery" in joined:
        if "recovery" in body.lower() or "recover" in body.lower():
            topic_boost += 3.0
    if "fraud" in joined or "unauthorised" in joined or "unauthorized" in joined:
        if "fraud" in body.lower() or "unauthorised" in body.lower():
            topic_boost += 3.0
    return float(overlap) + policy_boost + topic_boost


def _chunk_in_scope(db: Session, user: SessionUser, chunk: Chunk) -> bool:
    versions = list(
        db.execute(
            select(PolicyVersion).where(
                PolicyVersion.policy_id == chunk.policy_id,
                PolicyVersion.version == chunk.policy_version,
            )
        ).scalars()
    )
    if not versions:
        return True
    return policy_version_in_scope(versions[0], user)


def retrieve(
    db: Session,
    user: SessionUser,
    question: str,
    *,
    top_k: int = DEFAULT_TOP_K,
) -> list[RetrievedChunk]:
    """Rank seeded chunks by lexical overlap; return top-k within entitlement."""
    question_tokens = _tokens(question)
    rows = list(db.execute(select(Chunk)).scalars())
    scored: list[tuple[float, Chunk]] = []
    for chunk in rows:
        if not _chunk_in_scope(db, user, chunk):
            continue
        score = _score(question_tokens, chunk.body, chunk.policy_id)
        if score > 0:
            scored.append((score, chunk))
    scored.sort(key=lambda item: (-item[0], item[1].chunk_id))
    results: list[RetrievedChunk] = []
    for rank, (score, chunk) in enumerate(scored[:top_k], start=1):
        results.append(
            RetrievedChunk(
                chunk_id=chunk.chunk_id,
                policy_id=chunk.policy_id,
                policy_version=chunk.policy_version,
                body=chunk.body,
                rank=rank,
                score=score,
            )
        )
    return results
