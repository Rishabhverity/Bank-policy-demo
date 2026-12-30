"""The approved policy repository on disk: the live manifest and the fixture packs.

A corpus id is either `live` or the name of a pack in `corpus/packs.yaml`. A pack is
the live manifest plus a declared change, and is indexed as its own corpus.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

CORPUS_DIR = Path(__file__).resolve().parents[2] / "corpus"
DOCUMENTS_DIR = CORPUS_DIR / "documents"
KB_DOCUMENTS_DIR = CORPUS_DIR / "knowledge_base" / "documents"
LIVE = "live"
_DOCUMENT_DIRS = (DOCUMENTS_DIR, KB_DOCUMENTS_DIR)


@dataclass(frozen=True)
class ResolvedCorpus:
    corpus_id: str
    title: str
    revision: int
    documents: list[dict[str, Any]]
    chunker: dict[str, Any] = field(default_factory=dict)
    ingest_faults: list[str] = field(default_factory=list)
    surfaces: list[str] = field(default_factory=list)


@lru_cache
def _live_manifest() -> dict[str, Any]:
    return yaml.safe_load((CORPUS_DIR / "manifest.yaml").read_text(encoding="utf-8"))


@lru_cache
def _packs() -> dict[str, Any]:
    return yaml.safe_load((CORPUS_DIR / "packs.yaml").read_text(encoding="utf-8"))["packs"]


def corpus_ids() -> list[str]:
    return [LIVE, *_packs().keys()]


def pack_info(corpus_id: str) -> dict[str, Any]:
    if corpus_id == LIVE:
        return {"title": "Live approved corpus", "surfaces": []}
    return _packs().get(corpus_id, {})


def resolve(corpus_id: str) -> ResolvedCorpus:
    """The manifest a corpus id stands for, with the pack's changes applied."""
    live = _live_manifest()
    documents = copy.deepcopy(live["documents"])
    if corpus_id == LIVE:
        return ResolvedCorpus(LIVE, "Live approved corpus", int(live["revision"]), documents)

    pack = _packs().get(corpus_id)
    if pack is None:
        raise KeyError(f"Unknown corpus {corpus_id!r}; expected one of {corpus_ids()}")

    removed = set(pack.get("remove") or [])
    documents = [d for d in documents if d["doc_id"] not in removed]
    by_id = {d["doc_id"]: d for d in documents}
    for doc_id, changes in (pack.get("patch") or {}).items():
        if doc_id in by_id:
            by_id[doc_id].update(changes)
    for doc_id, fields in (pack.get("remove_fields") or {}).items():
        if doc_id in by_id:
            for name in fields:
                by_id[doc_id].pop(name, None)
    for extra in pack.get("add") or []:
        documents.append(copy.deepcopy(extra))

    return ResolvedCorpus(
        corpus_id=corpus_id,
        title=pack.get("title", corpus_id),
        revision=int(pack.get("revision", live["revision"])),
        documents=documents,
        chunker=dict(pack.get("chunker") or {}),
        ingest_faults=list(pack.get("ingest_faults") or []),
        surfaces=list(pack.get("surfaces") or []),
    )


def read_document(file_name: str) -> str:
    """Return the document text. Only Markdown sources are parseable in this build.

    Looks in `corpus/documents` first, then the Knowledge Base document folder.
    """
    suffix = Path(file_name).suffix.lower()
    if suffix != ".md":
        raise ValueError(f"unsupported source format {suffix or '(none)'}")
    for base in _DOCUMENT_DIRS:
        path = base / file_name
        if path.exists():
            return path.read_text(encoding="utf-8")
    raise FileNotFoundError(f"source document {file_name} not found")


@lru_cache
def retrieval_eval_set() -> dict[str, Any]:
    return yaml.safe_load((CORPUS_DIR / "retrieval_eval.yaml").read_text(encoding="utf-8"))
