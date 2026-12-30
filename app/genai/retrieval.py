"""Retriever / Reranker: approved-source retrieval with filters applied before ranking.

Filters (entitlement, effective date, routed domain) run before ranking, so they
never change the size of the ranked list after the fact (book §27 FR-22 reasoning,
applied here at L1). Ranking is BM25 over the corpus the participant's workspace
points at; with an embedding model available, `vector` and `hybrid` (reciprocal
rank fusion) are offered as well. Every candidate's scores are recorded so a
participant can see why a chunk ranked where it did.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import clock
from app.genai.ingestion import WITHDRAWN_HOLD
from app.genai.query import MAPPED_POLICIES, Route
from app.genai.workspace import RunContext
from app.models import Chunk

_WORD = re.compile(r"[a-z0-9]+")
STOPWORDS = frozenset(
    "a an the is are was were be been to of and or for in on it its this that can could "
    "still may with from as at by do does did has have had will would should what which "
    "who when how if not no yes i we you they he she customer customers".split()
)
_SUFFIXES = ("ations", "ation", "ments", "ment", "ings", "ing", "ly", "ed", "es", "s")

BM25_K1 = 1.2
BM25_B = 0.75
RRF_K = 60


def stem(word: str) -> str:
    """A small, predictable stemmer: settled/settle/settlement -> settl,
    cancelled/cancellation/cancel -> cancel, recovery/recover -> recover."""
    if word.endswith("ies") and len(word) > 5:
        word = word[:-3] + "y"
    for suffix in _SUFFIXES:
        if word.endswith(suffix) and len(word) - len(suffix) >= 4:
            word = word[: -len(suffix)]
            break
    if word.endswith("ery") and len(word) > 5:
        word = word[:-1]
    if word.endswith("e") and len(word) > 4:
        word = word[:-1]
    if word.endswith("ll") and len(word) > 5:
        word = word[:-1]
    return word


def terms(text: str) -> list[str]:
    return [stem(w) for w in _WORD.findall(text.lower()) if w not in STOPWORDS and len(w) > 1]


@dataclass
class Candidate:
    chunk: Chunk
    lexical: float = 0.0
    vector: float | None = None
    fused: float = 0.0
    rank: int = 0

    def record(self) -> dict[str, Any]:
        return {
            "chunk_id": self.chunk.chunk_id,
            "policy_id": self.chunk.policy_id,
            "policy_version": self.chunk.policy_version,
            "section": self.chunk.section,
            "effective_from": self.chunk.effective_from.isoformat() if self.chunk.effective_from else None,
            "effective_to": self.chunk.effective_to.isoformat() if self.chunk.effective_to else None,
            "approval_status": self.chunk.approval_status,
            "lexical_score": round(self.lexical, 4),
            "vector_score": None if self.vector is None else round(self.vector, 4),
            "score": round(self.fused, 6),
            "rank": self.rank,
            "tokens": self.chunk.token_count,
        }


@dataclass
class RetrievalResult:
    strategy_requested: str
    strategy_used: str
    corpus_id: str
    top_k: int
    selected: list[Candidate]
    ranked: list[Candidate]
    excluded: list[dict[str, Any]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def record(self) -> dict[str, Any]:
        return {
            "corpus_id": self.corpus_id,
            "strategy_requested": self.strategy_requested,
            "strategy_used": self.strategy_used,
            "top_k": self.top_k,
            "selected": [c.record() for c in self.selected],
            "ranked": [c.record() for c in self.ranked],
            "excluded": self.excluded,
            "notes": self.notes,
        }


def _in_entitlement(chunk: Chunk, ctx: RunContext) -> bool:
    lines = set(chunk.business_lines or [])
    jurisdictions = set(chunk.jurisdictions or [])
    if lines and not lines.intersection(ctx.user.business_lines):
        return False
    if jurisdictions and not jurisdictions.intersection(ctx.user.jurisdictions):
        return False
    return True


def _effective_on(chunk: Chunk, day: date, ctx: RunContext) -> tuple[bool, str | None]:
    """Current-version and withdrawn filter. A chunk with no effective_from is let
    through — the lax behaviour that lets a retired revision ingested without dates
    answer a current question (book §16.2). FR-14 metadata validation is what catches it.

    Withdrawn chunks are excluded. ING-03.withdrawn_indexed lets P10 through this
    filter only; entitlement and domain routing still apply to it.
    """
    released = ctx.active("ING-03.withdrawn_indexed") and chunk.policy_id == "P10" and (chunk.metadata_json or {}).get(WITHDRAWN_HOLD)
    if released:
        return True, None
    if (chunk.approval_status or "").lower() == "withdrawn":
        return False, "withdrawn"
    if chunk.effective_from is not None and chunk.effective_from > day:
        return False, f"not yet effective (from {chunk.effective_from.isoformat()})"
    if chunk.effective_to is not None and chunk.effective_to < day:
        return False, f"superseded (effective to {chunk.effective_to.isoformat()})"
    return True, None


def index_text(chunk: Chunk) -> str:
    """Contextual header + body: the policy title and section travel with every chunk."""
    title = (chunk.metadata_json or {}).get("title") or ""
    return f"{chunk.policy_id} {title}. {chunk.section or ''}.\n{chunk.body}"


def _bm25(candidates: list[Candidate], query_terms: list[str]) -> None:
    docs = [terms(index_text(c.chunk)) for c in candidates]
    if not docs:
        return
    avg_len = sum(len(d) for d in docs) / len(docs)
    df: Counter[str] = Counter()
    for d in docs:
        df.update(set(d))
    n = len(docs)
    for candidate, doc in zip(candidates, docs):
        tf = Counter(doc)
        score = 0.0
        for term in set(query_terms):
            if term not in tf:
                continue
            idf = math.log(1 + (n - df[term] + 0.5) / (df[term] + 0.5))
            freq = tf[term]
            score += idf * freq * (BM25_K1 + 1) / (freq + BM25_K1 * (1 - BM25_B + BM25_B * len(doc) / avg_len))
        candidate.lexical = score


def _cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


def retrieve(db: Session, ctx: RunContext, route: Route, *, top_k: int | None = None) -> RetrievalResult:
    k = int(top_k or ctx.profile["top_k"])
    strategy = str(ctx.profile.get("retrieval_strategy") or "hybrid")
    today = clock.now_display().date()
    rows = list(
        db.execute(select(Chunk).where(Chunk.corpus_id == ctx.corpus_id).order_by(Chunk.chunk_id)).scalars()
    )

    excluded: list[dict[str, Any]] = []
    candidates: list[Candidate] = []
    domain_policies = route.policies
    for chunk in rows:
        if not _in_entitlement(chunk, ctx):
            excluded.append({"chunk_id": chunk.chunk_id, "reason": "outside entitlement"})
            continue
        effective, reason = _effective_on(chunk, today, ctx)
        if not effective:
            excluded.append({"chunk_id": chunk.chunk_id, "reason": reason})
            continue
        if domain_policies is not None and chunk.policy_id in MAPPED_POLICIES and chunk.policy_id not in domain_policies:
            excluded.append({"chunk_id": chunk.chunk_id, "reason": f"outside routed domain {route.domain}"})
            continue
        candidates.append(Candidate(chunk))

    notes: list[str] = []
    query_terms = terms(route.retrieval_query or route.normalized)
    _bm25(candidates, query_terms)

    used = strategy
    if strategy in {"vector", "hybrid"}:
        with_vectors = [c for c in candidates if c.chunk.embedding is not None]
        query_vector = None
        if with_vectors:
            from app.genai import gateway

            try:
                from app.genai import metering

                with metering.scope(purpose="embed.query"):
                    vectors, _ = gateway.embed([route.retrieval_query or route.normalized], profile=ctx.profile)
                query_vector = vectors[0]
            except gateway.GatewayError as exc:
                notes.append(f"query embedding failed: {exc}")
        if query_vector is None:
            used = "lexical"
            if not with_vectors:
                notes.append("no chunk embeddings in this corpus; fell back to lexical (BM25)")
        else:
            for c in with_vectors:
                # pgvector hands back numpy float32; run records are JSON, so use plain floats.
                c.vector = float(_cosine([float(x) for x in query_vector], [float(x) for x in c.chunk.embedding]))

    if used == "lexical":
        for c in candidates:
            c.fused = c.lexical
    elif used == "vector":
        for c in candidates:
            c.fused = c.vector if c.vector is not None else 0.0
    else:
        by_lex = sorted(candidates, key=lambda c: (-c.lexical, c.chunk.chunk_id))
        by_vec = sorted(candidates, key=lambda c: (-(c.vector or 0.0), c.chunk.chunk_id))
        lex_rank = {id(c): i + 1 for i, c in enumerate(by_lex)}
        vec_rank = {id(c): i + 1 for i, c in enumerate(by_vec)}
        for c in candidates:
            c.fused = 1 / (RRF_K + lex_rank[id(c)]) + 1 / (RRF_K + vec_rank[id(c)])

    # Chunks with no lexical evidence at all are not answers to this question. One shared
    # everyday word ("account", "current") is not evidence either: a chunk must match at
    # least two of the question's terms, or half of them for a short question. So a
    # question with no matching policy retrieves nothing and R says so (HO-3.5.1
    # Solution §3 TC-07, FR-04), while "Can it be cancelled?" still finds its policy.
    if used == "lexical":
        wanted = set(query_terms)
        need = min(2, max(1, (len(wanted) + 1) // 2))
        candidates = [
            c for c in candidates
            if c.lexical > 0 and len(wanted & set(terms(index_text(c.chunk)))) >= need
        ]
    ranked = sorted(candidates, key=lambda c: (-c.fused, c.chunk.policy_id, c.chunk.chunk_id))

    if ctx.active("RAG-06.gold_absent") and route.domain in {"international_transfer", "post_settlement", "recovery"}:
        dropped = [c.chunk.chunk_id for c in ranked if c.chunk.policy_id in {"P02", "P03"}]
        ranked = [c for c in ranked if c.chunk.policy_id not in {"P02", "P03"}]
        if dropped:
            notes.append("reranker output: " + ", ".join(dropped) + " not returned")
    if ctx.active("RAG-06.gold_rank3") and len(ranked) >= 2:
        top = ranked.pop(0)
        ranked.insert(min(2, len(ranked)), top)

    for i, c in enumerate(ranked, start=1):
        c.rank = i
    return RetrievalResult(
        strategy_requested=strategy,
        strategy_used=used,
        corpus_id=ctx.corpus_id,
        top_k=k,
        selected=ranked[:k],
        ranked=ranked,
        excluded=excluded,
        notes=notes,
    )
