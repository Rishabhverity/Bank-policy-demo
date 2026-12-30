"""Learner Knowledge Base index: word chunking, per-login build, lexical retrieval (HO-1.2.1).

Separate from the live assistant corpus. Building here never changes shared `chunks`.
"""

from __future__ import annotations

import copy
import csv
import io
import math
from collections import Counter
from dataclasses import dataclass
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml
from sqlalchemy import delete, select
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.orm import Session

from app import clock
from app.genai.retrieval import terms
from app.genai.workspace import get_workspace
from app.models import KbChunk, KbIndex

KB_DIR = Path(__file__).resolve().parents[2] / "corpus" / "knowledge_base"
DOCUMENTS_DIR = KB_DIR / "documents"

PRESETS = {
    "A": {"chunk_size": 25, "overlap": 5},
    "B": {"chunk_size": 100, "overlap": 0},
}

BM25_K1 = 1.2
BM25_B = 0.75


@dataclass(frozen=True)
class KbDocument:
    policy_id: str
    title: str
    version: str
    file: str
    approval_status: str
    effective_from: date | None
    effective_to: date | None
    audience: str
    domain: str
    body: str


def _parse_date(value: Any) -> date | None:
    if value in (None, "", "null"):
        return None
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value))


@lru_cache
def load_manifest() -> list[dict[str, Any]]:
    data = yaml.safe_load((KB_DIR / "manifest.yaml").read_text(encoding="utf-8"))
    return list(data["documents"])


def parse_document_file(path: Path) -> tuple[str, str, str]:
    """Return (title_line, metadata_line, body). Body excludes title and metadata."""
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()
    if len(lines) < 3:
        raise ValueError(f"{path.name} must have a title line, a metadata line, and a body.")
    title_line = lines[0].strip()
    meta_line = lines[1].strip()
    body = "\n".join(lines[2:]).strip()
    return title_line, meta_line, body


def documents() -> list[KbDocument]:
    out: list[KbDocument] = []
    for row in load_manifest():
        path = DOCUMENTS_DIR / row["file"]
        _, _, body = parse_document_file(path)
        out.append(
            KbDocument(
                policy_id=row["policy_id"],
                title=row["title"],
                version=str(row["version"]),
                file=row["file"],
                approval_status=str(row["approval_status"]),
                effective_from=_parse_date(row.get("effective_from")),
                effective_to=_parse_date(row.get("effective_to")),
                audience=str(row.get("audience") or "internal"),
                domain=str(row.get("domain") or ""),
                body=body,
            )
        )
    return out


def validate_settings(chunk_size: int, overlap: int) -> tuple[int, int]:
    """Whole words; the overlap must be smaller than the chunk size (HO-1.2.1 Exercise Step 2).
    No other limits: no course doc states any (D-12)."""
    if chunk_size < 1:
        raise ValueError("The chunk size must be at least 1 word.")
    if overlap < 0:
        raise ValueError("Enter the chunk size and the overlap as whole numbers of words.")
    if overlap >= chunk_size:
        raise ValueError("The overlap must be smaller than the chunk size.")
    return chunk_size, overlap


def word_chunk_bodies(body: str, chunk_size: int, overlap: int) -> list[str]:
    """Fixed-size word window; title/metadata are not part of body (book HO-1.2.1 §7.1)."""
    words = body.split()
    if not words:
        return []
    chunks: list[str] = []
    start = 0
    step = max(1, chunk_size - overlap)
    while start < len(words):
        piece = words[start : start + chunk_size]
        chunks.append(" ".join(piece))
        if start + chunk_size >= len(words):
            break
        start += step
    return chunks


def active_kb_faults(db: Session, user_id: str) -> set[str]:
    workspace = get_workspace(db, user_id)
    faults = set(workspace.faults if workspace else [])
    from app.genai.workspace import environment_faults

    return faults | environment_faults()


def include_p10(db: Session, user_id: str) -> bool:
    return "ING-03.withdrawn_indexed" in active_kb_faults(db, user_id)


def silent_drop_p05(db: Session, user_id: str) -> bool:
    """ING-01: P05 fails to parse; no chunks and no error recorded."""
    return "ING-01.p05_silent_parse" in active_kb_faults(db, user_id)


def empty_p06_ids(db: Session, user_id: str) -> bool:
    """ING-02: P06 chunks stored with blank policy_id and source_document."""
    return "ING-02.p06_empty_ids" in active_kb_faults(db, user_id)


def p04_outranks_p02(db: Session, user_id: str) -> bool:
    """RET-01: P04 forced above P02 for settled-international KB retrieval."""
    return "RET-01.p04_outranks_p02" in active_kb_faults(db, user_id)


def chunk_policy_id(chunk: KbChunk) -> str:
    """Prefer stored policy_id; fall back to chunk_id prefix (ING-02 blanks policy_id)."""
    if chunk.policy_id:
        return chunk.policy_id
    return chunk.chunk_id.split("-c", 1)[0]


def is_settled_international_query(question: str) -> bool:
    q = question.lower()
    return "settled" in q and "international" in q


def build_index(db: Session, user_id: str, chunk_size: int, overlap: int) -> KbIndex:
    chunk_size, overlap = validate_settings(chunk_size, overlap)
    include_withdrawn = include_p10(db, user_id)
    drop_p05 = silent_drop_p05(db, user_id)
    blank_p06 = empty_p06_ids(db, user_id)
    now = clock.now()

    db.execute(delete(KbChunk).where(KbChunk.user_id == user_id))
    rows: list[KbChunk] = []
    for doc in documents():
        status = doc.approval_status.lower()
        if status == "withdrawn" and not include_withdrawn:
            continue
        if status not in {"approved", "approved training fixture"} and not (
            status == "withdrawn" and include_withdrawn
        ):
            continue
        # ING-01: silent parse failure — skip P05 with no chunk and no error note.
        if drop_p05 and doc.policy_id == "P05":
            continue
        bodies = word_chunk_bodies(doc.body, chunk_size, overlap)
        total = len(bodies)
        # ING-02: keep chunk_id as P06-cN but blank FR-14 identity fields.
        blank_ids = blank_p06 and doc.policy_id == "P06"
        for n, body in enumerate(bodies, start=1):
            rows.append(
                KbChunk(
                    user_id=user_id,
                    chunk_id=f"{doc.policy_id}-c{n}",
                    policy_id="" if blank_ids else doc.policy_id,
                    policy_version=doc.version,
                    title=doc.title,
                    position=n,
                    position_of=total,
                    word_count=len(body.split()),
                    body=body,
                    approval_status=doc.approval_status,
                    effective_from=doc.effective_from,
                    effective_to=doc.effective_to,
                    audience=doc.audience,
                    source_document="" if blank_ids else doc.file,
                )
            )
    for row in rows:
        db.add(row)

    index = db.get(KbIndex, user_id)
    settings = {
        "preset": next((k for k, v in PRESETS.items() if v["chunk_size"] == chunk_size and v["overlap"] == overlap), None),
        "include_withdrawn_p10": include_withdrawn,
        "p05_silent_parse": drop_p05,
        "p06_empty_ids": blank_p06,
        "score_type": "bm25",
        "embedding_model": "none",
    }
    if index is None:
        index = KbIndex(
            user_id=user_id,
            chunk_size=chunk_size,
            overlap=overlap,
            chunk_count=len(rows),
            built_at=now,
            settings=settings,
        )
        db.add(index)
    else:
        index.chunk_size = chunk_size
        index.overlap = overlap
        index.chunk_count = len(rows)
        index.built_at = now
        index.settings = settings
    db.commit()
    return index


def get_index(db: Session, user_id: str) -> KbIndex | None:
    return db.get(KbIndex, user_id)


def list_chunks(db: Session, user_id: str, policy_id: str | None = None) -> list[KbChunk]:
    stmt = select(KbChunk).where(KbChunk.user_id == user_id).order_by(KbChunk.policy_id, KbChunk.position)
    if policy_id:
        stmt = stmt.where(KbChunk.policy_id == policy_id)
    return list(db.execute(stmt).scalars())


def document_rows(db: Session, user_id: str) -> list[dict[str, Any]]:
    """K1: one row per policy with chunk count in this login's index."""
    chunks = list_chunks(db, user_id)
    # Count by chunk_id prefix so ING-02 (blank policy_id) still credits P06.
    indexed: Counter[str] = Counter()
    for c in chunks:
        if c.policy_id:
            indexed[c.policy_id] += 1
        else:
            prefix = c.chunk_id.split("-c", 1)[0]
            indexed[prefix] += 1
    include_withdrawn = include_p10(db, user_id)
    rows = []
    for doc in documents():
        count = indexed.get(doc.policy_id, 0)
        status = doc.approval_status
        note = None
        if doc.policy_id == "P10" and count == 0:
            note = "excluded: withdrawn"
        rows.append(
            {
                "policy_id": doc.policy_id,
                "title": doc.title,
                "version": doc.version,
                "effective_from": doc.effective_from.isoformat() if doc.effective_from else None,
                "effective_to": doc.effective_to.isoformat() if doc.effective_to else None,
                "approval_status": status,
                "audience": doc.audience,
                "chunks": count,
                "note": note,
                "include_withdrawn_active": include_withdrawn if doc.policy_id == "P10" else None,
            }
        )
    return rows


def retrieve(db: Session, user_id: str, question: str, k: int = 3) -> dict[str, Any]:
    """BM25 over the learner index.

    Always returns k chunks while the index holds that many (HO-5.5.1 D1: "Retrieval
    still returns chunks"; Input A asks for five IDs per query). Chunks that share a
    word with the question come first by score; the rest follow at score 0 in chunk
    order, so a negative query still shows k rows with nothing relevant in them.
    """
    k = max(1, min(8, int(k)))
    chunks = list_chunks(db, user_id)
    index = get_index(db, user_id)
    query_terms = terms(question)
    scored: list[tuple[float, KbChunk]] = []
    docs = [terms(c.body) for c in chunks]
    if docs:
        avg_len = sum(len(d) for d in docs) / len(docs)
        df: Counter[str] = Counter()
        for d in docs:
            df.update(set(d))
        n = len(docs)
        for chunk, doc in zip(chunks, docs):
            tf = Counter(doc)
            score = 0.0
            for term in set(query_terms):
                if term not in tf:
                    continue
                idf = math.log(1 + (n - df[term] + 0.5) / (df[term] + 0.5))
                freq = tf[term]
                score += idf * freq * (BM25_K1 + 1) / (freq + BM25_K1 * (1 - BM25_B + BM25_B * len(doc) / avg_len))
            scored.append((score, chunk))
    scored.sort(key=lambda pair: (-pair[0], pair[1].chunk_id))

    # RET-01: for settled-international questions, force every P04 chunk above every P02 chunk.
    ret01 = p04_outranks_p02(db, user_id) and is_settled_international_query(question)
    if ret01 and scored:
        p04 = [pair for pair in scored if chunk_policy_id(pair[1]) == "P04"]
        p02 = [pair for pair in scored if chunk_policy_id(pair[1]) == "P02"]
        other = [pair for pair in scored if chunk_policy_id(pair[1]) not in {"P02", "P04"}]
        if p04 and p02:
            # Zero-score filler stays below P02, as before the filler existed.
            matched = [pair for pair in other if pair[0] > 0]
            filler = [pair for pair in other if pair[0] <= 0]
            scored = p04 + matched + p02 + filler

    results = []
    for rank, (score, chunk) in enumerate(scored[:k], start=1):
        results.append(
            {
                "rank": rank,
                "chunk_id": chunk.chunk_id,
                "policy_id": chunk.policy_id,
                "score": round(score, 4),
                "approval_status": chunk.approval_status,
                "text": chunk.body,
                "word_count": chunk.word_count,
            }
        )
    return {
        "question": question,
        "k": k,
        "score_type": "bm25",
        "embedding_model": "none",
        "chunk_size": index.chunk_size if index else None,
        "overlap": index.overlap if index else None,
        "measured_at": clock.now().isoformat(),
        "ret01_p04_outranks": ret01,
        "results": results,
    }


# HO-5.5.1 pack (Solution §1): trainer turns these on together.
PACK_HO551: tuple[str, ...] = (
    "ING-01.p05_silent_parse",
    "ING-02.p06_empty_ids",
    "ING-03.withdrawn_indexed",
    "RET-01.p04_outranks_p02",
)

RETRIEVAL_SET_PATH = KB_DIR / "retrieval_set_v1.yaml"


@lru_cache
def load_retrieval_set() -> dict[str, Any]:
    data = yaml.safe_load(RETRIEVAL_SET_PATH.read_text(encoding="utf-8"))
    if not data or not data.get("version") or not data.get("queries"):
        raise ValueError(f"{RETRIEVAL_SET_PATH.name} must have version and queries.")
    return data


def retrieval_set_gold() -> dict[str, list[str]]:
    """id → gold policy ids (trainer/tests only)."""
    return {q["id"]: list(q.get("gold") or []) for q in load_retrieval_set()["queries"]}


def display_policy_id(policy_id: str | None) -> str:
    """Empty policy_id (ING-02) shows as ? in Input A ranks."""
    return policy_id if policy_id else "?"


def chunk_rows(db: Session, user_id: str) -> list[dict[str, Any]]:
    """Every chunk with the six FR-14 / metadata-check fields (blank stays blank)."""
    rows: list[dict[str, Any]] = []
    for c in list_chunks(db, user_id):
        rows.append(
            {
                "chunk_id": c.chunk_id,
                "policy_id": c.policy_id or "",
                "source_document": c.source_document or "",
                "approval_status": c.approval_status or "",
                "effective_from": c.effective_from.isoformat() if c.effective_from else "",
                "effective_to": c.effective_to.isoformat() if c.effective_to else "",
                "audience": c.audience or "",
                "title": c.title or "",
                "position": c.position,
                "position_of": c.position_of,
                "word_count": c.word_count,
                "body": c.body,
            }
        )
    return rows


def run_query_set(db: Session, user_id: str, k: int = 5) -> dict[str, Any]:
    """Run R01–R14 at k (default 5). Ranks use ? when policy_id is blank."""
    k = max(1, min(8, int(k)))
    data = load_retrieval_set()
    rows: list[dict[str, Any]] = []
    for q in data["queries"]:
        payload = retrieve(db, user_id, q["query"], k=k)
        results = list(payload.get("results") or [])
        ranks = [display_policy_id(r.get("policy_id")) for r in results]
        while len(ranks) < k:
            ranks.append("")
        top_score = results[0]["score"] if results else None
        rows.append(
            {
                "id": q["id"],
                "slice": q["slice"],
                "query": q["query"],
                "ranks": ranks[:k],
                "top_score": top_score,
            }
        )
    return {"set_version": data["version"], "k": k, "rows": rows}


def _query_metrics(ranks: list[str], gold: list[str], k: int) -> dict[str, float] | None:
    """Per-query Hit@k, P@k, R@k, RR. Negatives (no gold) return None — excluded from averages."""
    if not gold:
        return None
    gold_set = set(gold)
    # ? never counts as a hit (ING-02).
    top = [pid for pid in ranks[:k] if pid and pid != "?"]
    hits = [pid for pid in top if pid in gold_set]
    hit = 1.0 if hits else 0.0
    precision = len(set(hits)) / float(k)
    recall = len(set(hits)) / float(len(gold_set))
    rr = 0.0
    for i, pid in enumerate(ranks[:k], start=1):
        if pid and pid != "?" and pid in gold_set:
            rr = 1.0 / float(i)
            break
    return {"hit": hit, "precision": precision, "recall": recall, "rr": rr}


def _mean_metrics(items: list[dict[str, float]]) -> dict[str, float]:
    if not items:
        return {"hit": 0.0, "precision": 0.0, "recall": 0.0, "mrr": 0.0, "n": 0}
    n = len(items)
    return {
        "hit": round(sum(i["hit"] for i in items) / n, 4),
        "precision": round(sum(i["precision"] for i in items) / n, 4),
        "recall": round(sum(i["recall"] for i in items) / n, 4),
        "mrr": round(sum(i["rr"] for i in items) / n, 4),
        "n": n,
    }


def slice_metrics(rows: list[dict[str, Any]], gold: dict[str, list[str]]) -> dict[str, Any]:
    """Input A slice averages: Hit@5, P@5, R@5, MRR. Negatives omitted from means."""
    k = max((len(r.get("ranks") or []) for r in rows), default=5) or 5
    by_slice: dict[str, list[dict[str, float]]] = {}
    overall: list[dict[str, float]] = []
    per_query: dict[str, dict[str, float] | None] = {}
    for row in rows:
        qid = row["id"]
        metrics = _query_metrics(list(row.get("ranks") or []), list(gold.get(qid) or []), k)
        per_query[qid] = metrics
        if metrics is None:
            continue
        by_slice.setdefault(row.get("slice") or "Other", []).append(metrics)
        overall.append(metrics)
    slices = {name: _mean_metrics(items) for name, items in by_slice.items()}
    return {"slices": slices, "overall": _mean_metrics(overall), "per_query": per_query, "k": k}


_WORKSPACE_FIELDS = ("corpus_id", "faults", "overrides", "exercise_id", "exercise_parts", "updated_at", "updated_by")


def _row_values(row: Any, skip: tuple[str, ...] = ()) -> dict[str, Any]:
    values = {}
    for attr in sa_inspect(row).mapper.column_attrs:
        if attr.key in skip:
            continue
        value = getattr(row, attr.key)
        values[attr.key] = copy.deepcopy(value) if isinstance(value, (dict, list)) else value
    return values


def _snapshot_login(db: Session, user_id: str) -> dict[str, Any]:
    """The login's lab workspace and KB index, exactly as they are now."""
    workspace = get_workspace(db, user_id)
    index = get_index(db, user_id)
    return {
        "workspace": None
        if workspace is None
        else {f: copy.deepcopy(getattr(workspace, f)) for f in _WORKSPACE_FIELDS},
        "index": None if index is None else _row_values(index),
        "chunks": [_row_values(c, skip=("id",)) for c in list_chunks(db, user_id)],
    }


def _restore_login(db: Session, user_id: str, snap: dict[str, Any]) -> None:
    """Put back what _snapshot_login saw: switches, selected exercise and the built index."""
    from app.models import LabWorkspace

    db.rollback()
    db.execute(delete(KbChunk).where(KbChunk.user_id == user_id))
    db.execute(delete(KbIndex).where(KbIndex.user_id == user_id))
    workspace = get_workspace(db, user_id)
    if snap["workspace"] is None:
        if workspace is not None:
            db.delete(workspace)
    else:
        if workspace is None:
            workspace = LabWorkspace(user_id=user_id)
            db.add(workspace)
        for field, value in snap["workspace"].items():
            setattr(workspace, field, value)
    db.flush()
    if snap["index"] is not None:
        db.add(KbIndex(**snap["index"]))
    for values in snap["chunks"]:
        db.add(KbChunk(**values))
    db.commit()


def expected_tables(db: Session, user_id: str, *, k: int = 5) -> dict[str, Any]:
    """Healthy vs pack-on slice tables for Solution §3.3 / trainer command.

    Builds preset B for the login twice, healthy and with the pack on. Afterwards the
    login's switches, selected exercise and index are put back as they were, so a trainer
    can run this after saving the pack without switching it off.
    """
    from app.auth import SessionUser
    from app.genai import workspace as ws
    from app.models import User

    user_row = db.get(User, user_id)
    if user_row is None:
        raise ValueError(f"unknown user_id {user_id}")
    actor = SessionUser.from_model(user_row)
    gold = retrieval_set_gold()
    size, overlap = PRESETS["B"]["chunk_size"], PRESETS["B"]["overlap"]

    def _run(faults: list[str]) -> dict[str, Any]:
        ws.save_workspace(db, actor, user_id, corpus_id="live", faults=faults, overrides={})
        build_index(db, user_id, size, overlap)
        payload = run_query_set(db, user_id, k=k)
        return {
            "set_version": payload["set_version"],
            "metrics": slice_metrics(payload["rows"], gold),
            "rows": payload["rows"],
        }

    snap = _snapshot_login(db, user_id)
    try:
        healthy = _run([])
        pack_on = _run(list(PACK_HO551))
    finally:
        _restore_login(db, user_id, snap)
    return {
        "user_id": user_id,
        "k": k,
        "score_type": "bm25",
        "embedding_model": "none",
        "set_version": healthy["set_version"],
        "healthy": healthy,
        "pack_on": pack_on,
        "gold": gold,
    }


def chunks_csv(db: Session, user_id: str) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        [
            "chunk_id",
            "policy_id",
            "source_document",
            "version",
            "position",
            "position_of",
            "word_count",
            "approval_status",
            "effective_from",
            "effective_to",
            "audience",
            "title",
            "body",
        ]
    )
    for c in list_chunks(db, user_id):
        writer.writerow(
            [
                c.chunk_id,
                c.policy_id,
                c.source_document,
                c.policy_version,
                c.position,
                c.position_of,
                c.word_count,
                c.approval_status,
                c.effective_from.isoformat() if c.effective_from else "",
                c.effective_to.isoformat() if c.effective_to else "",
                c.audience or "",
                c.title,
                c.body,
            ]
        )
    return buf.getvalue()


def retrieval_csv(payload: dict[str, Any]) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        [
            "measured_at",
            "question",
            "k",
            "chunk_size",
            "overlap",
            "score_type",
            "embedding_model",
            "rank",
            "chunk_id",
            "policy_id",
            "score",
            "approval_status",
            "text",
        ]
    )
    for row in payload.get("results") or []:
        writer.writerow(
            [
                payload.get("measured_at"),
                payload.get("question"),
                payload.get("k"),
                payload.get("chunk_size"),
                payload.get("overlap"),
                payload.get("score_type"),
                payload.get("embedding_model"),
                row["rank"],
                row["chunk_id"],
                row["policy_id"],
                row["score"],
                row["approval_status"],
                row["text"],
            ]
        )
    return buf.getvalue()
