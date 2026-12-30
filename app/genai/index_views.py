"""Read-only views over an indexed corpus for the ingestion exercises (RAG-01 to RAG-04).

These functions report what is in the index. Verdict columns apply the book's written
oracle (FR-13, FR-14, FR-15) so a participant can check their own reading against it.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import clock
from app.genai import corpus as corpus_store
from app.genai.ingestion import WITHDRAWN_HOLD, validate_metadata
from app.models import Chunk, IngestionRun


def chunks(db: Session, corpus_id: str) -> list[Chunk]:
    """Chunks the document list and FR-13/FR-14/FR-15 checks should show.

    Withdrawn P10 rows stay in the table for retrieval, marked withdrawn_hold, and
    are omitted here so the healthy list still reports that document as excluded.
    """
    rows = list(
        db.execute(select(Chunk).where(Chunk.corpus_id == corpus_id).order_by(Chunk.doc_id, Chunk.chunk_id)).scalars()
    )
    return [chunk for chunk in rows if not (chunk.metadata_json or {}).get(WITHDRAWN_HOLD)]


def latest_ingestion(db: Session, corpus_id: str) -> IngestionRun | None:
    return db.execute(
        select(IngestionRun)
        .where(IngestionRun.corpus_id == corpus_id)
        .order_by(IngestionRun.ingestion_id.desc())
        .limit(1)
    ).scalar_one_or_none()


def fr13_verdict(chunk: Chunk) -> tuple[bool, str]:
    if chunk.structure_intact:
        return True, "structures intact"
    if chunk.continuation_prev or chunk.continuation_next:
        links = ", ".join(filter(None, [chunk.continuation_prev and f"from {chunk.continuation_prev}", chunk.continuation_next and f"to {chunk.continuation_next}"]))
        return True, f"oversize structure split with continuation marker ({links})"
    return False, "structure split inside the chunk with no continuation marker"


def documents_view(db: Session, corpus_id: str) -> list[dict[str, Any]]:
    """Per document: the source text and its chunks with spans and FR-13 verdicts."""
    resolved = corpus_store.resolve(corpus_id)
    by_doc: dict[str, list[Chunk]] = {}
    for chunk in chunks(db, corpus_id):
        by_doc.setdefault(chunk.doc_id, []).append(chunk)
    out = []
    for doc in resolved.documents:
        try:
            source = corpus_store.read_document(str(doc.get("file") or ""))
        except (OSError, ValueError) as exc:
            source = f"(source not readable: {exc})"
        rows = []
        for chunk in by_doc.get(doc["doc_id"], []):
            ok, reason = fr13_verdict(chunk)
            rows.append(
                {
                    "chunk": chunk,
                    "span": f"{chunk.char_start}–{chunk.char_end}",
                    "source_excerpt": source[chunk.char_start : chunk.char_end] if not source.startswith("(source") else "",
                    "fr13_pass": ok,
                    "fr13_reason": reason,
                }
            )
        out.append({"doc": doc, "source": source, "chunks": rows})
    return out


def metadata_view(db: Session, corpus_id: str) -> list[dict[str, Any]]:
    rows = []
    for chunk in chunks(db, corpus_id):
        raw = (chunk.metadata_json or {}).get("manifest") or {}
        problems = validate_metadata(raw)
        rows.append(
            {
                "chunk_id": chunk.chunk_id,
                "doc_id": chunk.doc_id,
                "raw": {name: raw.get(name, "(missing)") for name in ("effective_from", "effective_to", "approval_status", "audience")},
                "typed": {
                    "effective_from": chunk.effective_from.isoformat() if chunk.effective_from else None,
                    "effective_to": chunk.effective_to.isoformat() if chunk.effective_to else None,
                    "approval_status": chunk.approval_status,
                    "audience": chunk.audience,
                },
                "problems": problems,
                "pass": not problems,
            }
        )
    return rows


def reconciliation(db: Session, corpus_id: str) -> dict[str, Any]:
    resolved = corpus_store.resolve(corpus_id)
    indexed: dict[str, int] = {}
    statuses: dict[str, str | None] = {}
    for chunk in chunks(db, corpus_id):
        indexed[chunk.doc_id] = indexed.get(chunk.doc_id, 0) + 1
        statuses[chunk.doc_id] = chunk.approval_status
    run = latest_ingestion(db, corpus_id)
    rows = []
    for doc in resolved.documents:
        status = str(doc.get("approval_status") or "").lower()
        count = indexed.get(doc["doc_id"], 0)
        if status == "approved" and count == 0:
            finding = "approved document has no chunks in the index"
        elif status != "approved" and count > 0:
            finding = f"{status or 'unknown-status'} document contributes chunks"
        else:
            finding = None
        recorded = next((d for d in (run.documents if run else []) if d["doc_id"] == doc["doc_id"]), None)
        rows.append(
            {
                "doc_id": doc["doc_id"],
                "approval_status": status or "(missing)",
                "chunks": count,
                "ingestion_record": recorded,
                "finding": finding,
            }
        )
    return {
        "corpus_id": corpus_id,
        "rows": rows,
        "errors": run.errors if run else [],
        "ingestion": run,
        "pass": all(r["finding"] is None for r in rows),
    }


def _current_versions(db: Session, corpus_id: str) -> dict[str, list[str]]:
    today = clock.now_display().date()
    current: dict[str, set[str]] = {}
    for chunk in chunks(db, corpus_id):
        if chunk.effective_from and chunk.effective_from > today:
            continue
        if chunk.effective_to and chunk.effective_to < today:
            continue
        current.setdefault(chunk.policy_id, set()).add(chunk.policy_version)
    return {policy: sorted(versions) for policy, versions in sorted(current.items())}


def diff(db: Session, old: str, new: str) -> dict[str, Any]:
    a = {c.chunk_id: c for c in chunks(db, old)}
    b = {c.chunk_id: c for c in chunks(db, new)}
    docs_a = {c.doc_id for c in a.values()}
    docs_b = {c.doc_id for c in b.values()}
    changed = []
    for cid in sorted(a.keys() & b.keys()):
        x, y = a[cid], b[cid]
        fields = [
            name
            for name in ("body", "effective_from", "effective_to", "approval_status", "audience", "structure_intact")
            if getattr(x, name) != getattr(y, name)
        ]
        if fields:
            changed.append(
                {
                    "chunk_id": cid,
                    "fields": fields,
                    "old": {f: str(getattr(x, f)) for f in fields if f != "body"},
                    "new": {f: str(getattr(y, f)) for f in fields if f != "body"},
                }
            )
    current_old = _current_versions(db, old)
    current_new = _current_versions(db, new)
    return {
        "old": old,
        "new": new,
        "revision_old": next(iter(a.values())).revision if a else None,
        "revision_new": next(iter(b.values())).revision if b else None,
        "documents_added": sorted(docs_b - docs_a),
        "documents_removed": sorted(docs_a - docs_b),
        "chunks_added": sorted(b.keys() - a.keys()),
        "chunks_removed": sorted(a.keys() - b.keys()),
        "chunks_changed": changed,
        "current_old": current_old,
        "current_new": current_new,
        "policies_with_two_current_versions": [p for p, v in current_new.items() if len(v) > 1],
        "policies_lost": sorted(set(current_old) - set(current_new)),
    }
