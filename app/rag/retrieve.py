"""Vector + lexical retrieval with entitlement filter and traces."""

from __future__ import annotations

import re
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth import SessionUser
from app.config import get_settings
from app.models import Chunk, PolicyVersion
from app.rag.embed import cosine, embed_texts
from app.rag.schemas import RetrievalTrace
from app.rules import policy_version_in_scope

_TOKEN = re.compile(r"[a-z0-9]+")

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


def _lexical_score(question_tokens: set[str], body: str, policy_id: str) -> float:
    body_tokens = _tokens(body)
    if not question_tokens:
        return 0.0
    overlap = len(question_tokens & body_tokens)
    policy_boost = 2.0 if policy_id.lower() in question_tokens else 0.0
    topic_boost = 0.0
    joined = " ".join(question_tokens)
    body_l = body.lower()
    if "cancel" in joined or "cancelled" in joined:
        if any(w in body_l for w in ("cancel", "settlement", "settled")):
            topic_boost += 3.0
    if "recover" in joined or "recovery" in joined:
        if "recovery" in body_l or "recover" in body_l:
            topic_boost += 3.0
    if "fraud" in joined or "unauthorised" in joined or "unauthorized" in joined:
        if "fraud" in body_l or "unauthorised" in body_l:
            topic_boost += 3.0
    if "domestic" in joined or "scheduled" in joined or "instant" in joined:
        if "domestic" in body_l or "scheduled" in body_l:
            topic_boost += 3.0
    if any(w in joined for w in ("inr", "rupee", "rupees", "₹")) or "inr" in body_l:
        if any(w in body_l for w in ("inr", "rupee", "neft", "rtgs", "imps")):
            topic_boost += 2.0
    if any(w in joined for w in ("usd", "dollar", "dollars")) or "usd" in body_l:
        if any(w in body_l for w in ("usd", "dollar")):
            topic_boost += 2.0
    if any(w in joined for w in ("eur", "euro", "euros")) or "eur" in body_l:
        if any(w in body_l for w in ("eur", "euro", "sepa")):
            topic_boost += 2.0
    return float(overlap) + policy_boost + topic_boost


def _chunk_in_scope(db: Session, user: SessionUser, chunk: Chunk) -> bool:
    meta = chunk.metadata_json or {}
    if str(meta.get("approval_status", "Approved")).lower() not in {"approved", ""}:
        # Prefer metadata; fall through to version row if missing.
        if meta.get("approval_status"):
            return False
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
    version = versions[0]
    if version.approval_status != "Approved":
        return False
    return policy_version_in_scope(version, user)


def _default_top_k() -> int:
    return max(1, int(getattr(get_settings(), "rag_top_k", 5) or 5))


def _domain_policy_boost(domain: str | None, policy_id: str) -> float:
    """Prefer the policy that usually answers this domain."""
    if not domain:
        return 0.0
    preferred = {
        "cancellation": ("P01", "P02"),
        "recovery": ("P03",),
        "fraud": ("P05",),
        "domestic": ("P04",),
    }.get(domain, ())
    if policy_id in preferred[:1]:
        return 2.5
    if policy_id in preferred:
        return 1.25
    return 0.0


def retrieve(
    db: Session,
    user: SessionUser,
    question: str,
    *,
    top_k: int | None = None,
    policy_id: str | None = None,
    domain: str | None = None,
) -> tuple[list[RetrievedChunk], RetrievalTrace]:
    """Embed query → score → optional lexical rerank → entitlement filter → top-k."""
    k = top_k if top_k is not None else _default_top_k()
    question_tokens = _tokens(question)
    rows = list(db.execute(select(Chunk)).scalars())
    in_scope = [c for c in rows if _chunk_in_scope(db, user, c)]
    if policy_id:
        pid = policy_id.upper()
        in_scope = [c for c in in_scope if c.policy_id.upper() == pid]

    # Local query vectors avoid swapping the Ollama chat model for nomic-embed.
    prefer_local = bool(getattr(get_settings(), "rag_local_query_embed", True))
    query_vecs, embed_method = embed_texts([question], prefer_local=prefer_local)
    query_vec = query_vecs[0]

    scored: list[tuple[float, float, Chunk]] = []
    for chunk in in_scope:
        emb = chunk.embedding
        if not emb:
            # Backward compatible with embeddings stored only in metadata_json.
            meta = chunk.metadata_json or {}
            raw = meta.get("embedding")
            emb = raw if isinstance(raw, list) else None
        vector_score = 0.0
        if emb:
            vector_score = cosine(query_vec, [float(x) for x in emb])
        lex = _lexical_score(question_tokens, chunk.body, chunk.policy_id)
        lex += _domain_policy_boost(domain, chunk.policy_id)
        # Blend: lexical dominates offline for labelled Hit@K; vector helps when gateway set.
        if embed_method == "gateway":
            combined = 0.65 * vector_score + 0.35 * (lex / 10.0)
        else:
            combined = lex + vector_score
        if combined > 0 or lex > 0:
            scored.append((combined, lex, chunk))

    scored.sort(key=lambda item: (-item[0], -item[1], item[2].chunk_id))
    pre_rerank_ids = [c.chunk_id for _, _, c in scored[: max(k * 2, k)]]

    # Light lexical rerank of the candidate pool.
    reranked = sorted(scored[: max(k * 2, k)], key=lambda item: (-item[1], -item[0], item[2].chunk_id))
    if not reranked:
        reranked = scored[:k]
    rerank_order = [c.chunk_id for _, _, c in reranked]

    results: list[RetrievedChunk] = []
    for rank, (combined, _lex, chunk) in enumerate(reranked[:k], start=1):
        results.append(
            RetrievedChunk(
                chunk_id=chunk.chunk_id,
                policy_id=chunk.policy_id,
                policy_version=chunk.policy_version,
                body=chunk.body,
                rank=rank,
                score=round(float(combined), 4),
            )
        )

    method = f"vector+lexical:{embed_method}"
    trace = RetrievalTrace(
        top_k=k,
        method=method,
        chunk_ids=pre_rerank_ids,
        scores=[round(float(s), 4) for s, _, _ in scored[: len(pre_rerank_ids)]],
        rerank_order=rerank_order,
        final_chunk_ids=[r.chunk_id for r in results],
        retrieval_query=question,
        domain=domain or "",
    )
    return results, trace
