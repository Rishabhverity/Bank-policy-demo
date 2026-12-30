"""Ingestion: chunking, metadata attachment and indexing (book §16, FR-13 to FR-15).

The chunking policy is structure-aware: a chunk boundary is never placed inside a
table, a numbered clause or a list. Sections always start a new chunk. Blocks are
packed up to the target size; a structure larger than the ceiling is split at item
boundaries and each part carries a continuation marker naming its neighbour.

Fixture packs can change the policy (forced splits, no continuation markers) or the
ingestion behaviour (silent parse failure, indexing unapproved documents, silently
dropping a document) so that each §16.2 ingestion defect can be produced on demand.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app import clock
from app.genai import corpus as corpus_store
from app.genai.tokens import count_tokens
from app.models import Chunk, IngestionRun

TARGET_TOKENS = 400
CEILING_TOKENS = 600

APPROVAL_VALUES = ("approved", "draft", "withdrawn")
#: Chunks written for withdrawn P10 but hidden from the document list. Retrieval
#: excludes them unless ING-03.withdrawn_indexed is on for that login.
WITHDRAWN_HOLD = "withdrawn_hold"
AUDIENCE_VALUES = ("internal", "customer-facing")
FILTER_FIELDS = ("effective_from", "approval_status", "audience")

_CLAUSE = re.compile(r"^\d+\.\d+\s")
_SENTENCE = re.compile(r"(?<=[.;])\s+")


# ----------------------------------------------------------------------- parsing


@dataclass
class Block:
    kind: str  # title | heading | paragraph | clause | list | table
    lines: list[tuple[int, int, str]]  # (start, end, text) per source line
    structures: list[str] = field(default_factory=list)

    @property
    def start(self) -> int:
        return self.lines[0][0]

    @property
    def end(self) -> int:
        return self.lines[-1][1]

    @property
    def text(self) -> str:
        return "\n".join(line for _, _, line in self.lines)

    @property
    def splittable(self) -> bool:
        return self.kind in {"clause", "list", "table", "paragraph"}


def _source_lines(text: str) -> list[tuple[int, int, str]]:
    out: list[tuple[int, int, str]] = []
    offset = 0
    for raw in text.split("\n"):
        out.append((offset, offset + len(raw), raw))
        offset += len(raw) + 1
    return out


def parse_blocks(text: str) -> list[Block]:
    """Split a Markdown policy document into structural blocks with source offsets."""
    blocks: list[Block] = []
    current: Block | None = None

    def close() -> None:
        nonlocal current
        if current is not None:
            blocks.append(current)
            current = None

    for start, end, line in _source_lines(text):
        stripped = line.strip()
        if not stripped:
            close()
            continue
        if stripped.startswith("# "):
            close()
            blocks.append(Block("title", [(start, end, line)]))
            continue
        if stripped.startswith("## "):
            close()
            blocks.append(Block("heading", [(start, end, line)]))
            continue
        if stripped.startswith("|"):
            if current is None or current.kind != "table":
                close()
                current = Block("table", [], ["table"])
            current.lines.append((start, end, line))
            continue
        if stripped.startswith("- "):
            continuing = current is not None and (
                current.kind == "list" or (current.kind == "clause" and "list" in current.structures)
            )
            if not continuing:
                close()
                # A list introduced by a clause ending in ':' belongs to that clause.
                previous = blocks[-1] if blocks else None
                if previous is not None and previous.kind == "clause" and previous.text.rstrip().endswith(":"):
                    current = blocks.pop()
                    if "list" not in current.structures:
                        current.structures.append("list")
                    current.kind = "clause"
                else:
                    current = Block("list", [], ["list"])
            current.lines.append((start, end, line))
            continue
        if _CLAUSE.match(stripped):
            close()
            current = Block("clause", [(start, end, line)], ["clause"])
            continue
        if current is None:
            current = Block("paragraph", [(start, end, line)])
        else:
            current.lines.append((start, end, line))
    close()
    return blocks


# --------------------------------------------------------------------- chunking


@dataclass
class DraftChunk:
    lines: list[tuple[int, int, str]]
    structures: list[str]
    intact: bool = True
    section: str | None = None
    prev_marker: bool = False
    next_marker: bool = False

    @property
    def text(self) -> str:
        return "\n".join(line for _, _, line in self.lines)

    @property
    def tokens(self) -> int:
        return count_tokens(self.text)


def _split_items(block: Block) -> list[list[tuple[int, int, str]]]:
    """Item boundaries a structure may be split at: rows, list items, or sentences."""
    if block.kind == "table":
        head, body = block.lines[:2], block.lines[2:]
        return [head + [row] for row in body] if body else [head]
    if len(block.lines) > 1:
        return [[line] for line in block.lines]
    start, _, text = block.lines[0]
    pieces: list[list[tuple[int, int, str]]] = []
    cursor = 0
    for sentence in _SENTENCE.split(text):
        idx = text.find(sentence, cursor)
        pieces.append([(start + idx, start + idx + len(sentence), sentence)])
        cursor = idx + len(sentence)
    return pieces


def chunk_document(
    doc_id: str,
    text: str,
    *,
    target: int = TARGET_TOKENS,
    ceiling: int = CEILING_TOKENS,
    continuation_markers: bool = True,
    forced_splits: list[str] | None = None,
) -> list[DraftChunk]:
    blocks = parse_blocks(text)
    forced = list(forced_splits or [])
    chunks: list[DraftChunk] = []
    preface: list[Block] = []
    section_heading: Block | None = None
    current: DraftChunk | None = None

    def start_chunk() -> DraftChunk:
        lines: list[tuple[int, int, str]] = []
        for block in preface:
            lines.extend(block.lines)
        preface.clear()
        if section_heading is not None:
            lines.extend(section_heading.lines)
        return DraftChunk(
            lines=lines,
            structures=[],
            section=section_heading.text.lstrip("# ").strip() if section_heading else None,
        )

    def flush() -> None:
        nonlocal current
        if current is not None and any(
            not line.lstrip().startswith(("#",)) for _, _, line in current.lines
        ):
            chunks.append(current)
        current = None

    def add(block_lines: list[tuple[int, int, str]], structures: list[str], intact: bool) -> None:
        nonlocal current
        if current is None:
            current = start_chunk()
        current.lines.extend(block_lines)
        for s in structures:
            if s not in current.structures:
                current.structures.append(s)
        current.intact = current.intact and intact

    for block in blocks:
        if block.kind == "title" or (block.kind == "paragraph" and section_heading is None):
            preface.append(block)
            continue
        if block.kind == "heading":
            flush()
            section_heading = block
            continue

        split_after = next(
            (marker for marker in forced if any(line.strip() == marker for _, _, line in block.lines)),
            None,
        )
        if split_after is not None:
            # Forced boundary inside the structure: the §16.2 split-table defect.
            index = next(i for i, (_, _, line) in enumerate(block.lines) if line.strip() == split_after)
            add(block.lines[: index + 1], [f"{s}:partial" for s in block.structures], False)
            flush()
            add(block.lines[index + 1 :], [f"{s}:partial" for s in block.structures], False)
            continue

        tokens = count_tokens(block.text)
        if tokens > ceiling and block.splittable:
            flush()
            parts: list[list[tuple[int, int, str]]] = []
            buffer: list[tuple[int, int, str]] = []
            for item in _split_items(block):
                candidate = buffer + [line for line in item if line not in buffer]
                if buffer and count_tokens("\n".join(t for _, _, t in candidate)) > target:
                    parts.append(buffer)
                    buffer = [line for line in item if not (block.kind == "table" and line in block.lines[:2])]
                    if block.kind == "table":
                        buffer = block.lines[:2] + buffer
                else:
                    buffer = candidate
            if buffer:
                parts.append(buffer)
            for n, part in enumerate(parts):
                add(part, [f"{s}:partial" for s in block.structures] or ["paragraph:partial"], False)
                if current is not None and continuation_markers:
                    current.prev_marker = n > 0
                    current.next_marker = n < len(parts) - 1
                flush()
            continue

        if current is not None and current.tokens + tokens > target and len(current.lines) > (
            1 if section_heading else 0
        ):
            flush()
        add(block.lines, block.structures, True)
    flush()
    # Flat Knowledge Base files have no ## sections: the whole document sits in
    # preface. Emit it as one chunk so live ingestion still indexes those policies.
    if not chunks and preface:
        lines: list[tuple[int, int, str]] = []
        for block in preface:
            lines.extend(block.lines)
        preface.clear()
        if lines:
            chunks.append(DraftChunk(lines=lines, structures=["paragraph"], section=None))
    return chunks


# --------------------------------------------------------------------- metadata


def _json_safe(value: Any) -> Any:
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    return value


def parse_date(value: Any) -> date | None:
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value)
        except ValueError:
            return None
    return None


def validate_metadata(raw: dict[str, Any]) -> list[dict[str, str]]:
    """FR-14: every retrieval-filter field populated and correctly typed."""
    problems: list[dict[str, str]] = []
    for name in FILTER_FIELDS:
        if name not in raw:
            problems.append({"field": name, "problem": "missing"})
            continue
        value = raw[name]
        if value is None:
            problems.append({"field": name, "problem": "not populated"})
            continue
        if name == "effective_from":
            if not isinstance(value, str) or parse_date(value) is None:
                problems.append(
                    {"field": name, "problem": f"wrong type: {type(value).__name__} {value!r}, expected ISO date"}
                )
        elif name == "approval_status":
            if not isinstance(value, str) or value.lower() not in APPROVAL_VALUES:
                problems.append({"field": name, "problem": f"invalid value {value!r}"})
        elif name == "audience":
            if not isinstance(value, str) or value.lower() not in AUDIENCE_VALUES:
                problems.append(
                    {"field": name, "problem": f"wrong type: {type(value).__name__} {value!r}, expected one of {AUDIENCE_VALUES}"}
                )
    return problems


# --------------------------------------------------------------------- indexing


def _next_ingestion_id(db: Session) -> str:
    highest = db.execute(select(func.max(IngestionRun.ingestion_id))).scalar_one_or_none()
    number = int(str(highest).rsplit("-", 1)[-1]) + 1 if highest else 1
    return f"ING-{number:06d}"


#: Usage for re-indexing is platform overhead, not a candidate's: billed to SYSTEM unless an actor is given.
SYSTEM_PRINCIPAL = "SYSTEM"


def ingest(db: Session, corpus_id: str, *, embed: bool = False, commit: bool = True, actor: str | None = None) -> IngestionRun:
    """(Re)index one corpus. Replaces that corpus's chunks; no other corpus is touched."""
    resolved = corpus_store.resolve(corpus_id)
    chunker = resolved.chunker
    faults = set(resolved.ingest_faults)
    dropped = {f.split(":", 1)[1] for f in faults if f.startswith("drop_doc:")}
    now = clock.now()

    run = IngestionRun(
        ingestion_id=_next_ingestion_id(db),
        corpus_id=corpus_id,
        revision=resolved.revision,
        started_at=now,
        manifest={"documents": [_json_safe_doc(d) for d in resolved.documents]},
        documents=[],
        errors=[],
        settings={
            "target_tokens": int(chunker.get("target_tokens", TARGET_TOKENS)),
            "ceiling_tokens": int(chunker.get("ceiling_tokens", CEILING_TOKENS)),
            "continuation_markers": bool(chunker.get("continuation_markers", True)),
            "forced_splits": chunker.get("forced_splits") or [],
            "ingest_faults": sorted(faults),
        },
        stats={},
    )
    db.add(run)
    db.execute(delete(Chunk).where(Chunk.corpus_id == corpus_id))

    drafts_for_embedding: list[Chunk] = []
    for doc in resolved.documents:
        doc_id = doc["doc_id"]
        status = str(doc.get("approval_status") or "").lower()
        if doc_id in dropped:
            continue  # silent: no document record, no error (the §16.2 defect)
        # P10 is withdrawn. Its chunks are stored for the ING-03 retrieval switch, but
        # the ingestion record stays "excluded" and the document list does not count them.
        # This does not read the workspace: every login shares the same rows.
        held_out = status == "withdrawn" and doc.get("policy_id") == "P10"
        if status != "approved" and "index_unapproved" not in faults and not held_out:
            run.documents.append({"doc_id": doc_id, "outcome": "excluded", "reason": f"approval_status {status or 'missing'}"})
            continue
        try:
            text = corpus_store.read_document(str(doc.get("file") or ""))
        except (OSError, ValueError) as exc:
            if "silent_parse_failure" in faults:
                continue  # silent: nothing recorded
            run.documents.append({"doc_id": doc_id, "outcome": "failed", "reason": str(exc)})
            run.errors.append({"doc_id": doc_id, "file": doc.get("file"), "error": str(exc)})
            continue

        forced = [s["after_line"] for s in chunker.get("forced_splits") or [] if s.get("doc_id") == doc_id]
        drafts = chunk_document(
            doc_id,
            text,
            target=run.settings["target_tokens"],
            ceiling=run.settings["ceiling_tokens"],
            continuation_markers=run.settings["continuation_markers"],
            forced_splits=forced,
        )
        raw = _json_safe_doc(doc)
        ids = [f"{doc['policy_id']}-v{doc['version']}-{n:02d}" for n in range(1, len(drafts) + 1)]
        for n, draft in enumerate(drafts):
            prev_id = ids[n - 1] if draft.prev_marker else None
            next_id = ids[n + 1] if draft.next_marker else None
            body = draft.text
            if prev_id:
                body = f"[continued from {prev_id}]\n{body}"
            if next_id:
                body = f"{body}\n[continues in {next_id}]"
            chunk = Chunk(
                corpus_id=corpus_id,
                chunk_id=ids[n],
                policy_id=doc["policy_id"],
                policy_version=str(doc["version"]),
                doc_id=doc_id,
                source_document=str(doc.get("file") or ""),
                section=draft.section,
                body=body,
                token_count=count_tokens(body),
                char_start=draft.lines[0][0],
                char_end=draft.lines[-1][1],
                structure_intact=draft.intact,
                structures=draft.structures,
                continuation_prev=prev_id,
                continuation_next=next_id,
                effective_from=parse_date(doc.get("effective_from")),
                effective_to=parse_date(doc.get("effective_to")),
                approval_status=status or None,
                audience=doc.get("audience") if isinstance(doc.get("audience"), str) else None,
                business_lines=list(doc.get("business_lines") or []),
                jurisdictions=list(doc.get("jurisdictions") or []),
                metadata_json={"manifest": raw, "title": doc.get("title"), **({WITHDRAWN_HOLD: True} if held_out else {})},
                revision=resolved.revision,
                ingested_at=now,
                page=1,
                region=draft.section,
            )
            db.add(chunk)
            drafts_for_embedding.append(chunk)
        if held_out:
            run.documents.append({"doc_id": doc_id, "outcome": "excluded", "reason": f"approval_status {status or 'missing'}"})
        else:
            run.documents.append({"doc_id": doc_id, "outcome": "indexed", "chunks": len(drafts)})

    embedding_note = "skipped"
    if embed and drafts_for_embedding:
        from app.genai import gateway

        try:
            from app.genai import metering
            from app.genai.retrieval import index_text

            with metering.scope(user_id=actor or SYSTEM_PRINCIPAL, request_id=run.ingestion_id, purpose="embed.ingest"):
                vectors, model = gateway.embed([index_text(c) for c in drafts_for_embedding])
            for chunk, vector in zip(drafts_for_embedding, vectors):
                chunk.embedding = vector
                chunk.embedding_model = model
            embedding_note = f"{model} · {len(vectors[0]) if vectors else 0} dims"
        except gateway.GatewayError as exc:
            embedding_note = f"unavailable: {exc}"

    run.finished_at = clock.now()
    run.stats = {
        "documents_in_manifest": len(resolved.documents),
        "documents_indexed": sum(1 for d in run.documents if d["outcome"] == "indexed"),
        "chunks": sum(1 for chunk in drafts_for_embedding if not (chunk.metadata_json or {}).get(WITHDRAWN_HOLD)),
        "errors": len(run.errors),
        "embedding": embedding_note,
    }
    if commit:
        db.commit()
    return run


def _json_safe_doc(doc: dict[str, Any]) -> dict[str, Any]:
    return {key: _json_safe(value) for key, value in doc.items()}


def ingest_all(db: Session, *, embed: bool = False) -> list[IngestionRun]:
    return [ingest(db, corpus_id, embed=embed) for corpus_id in corpus_store.corpus_ids()]
