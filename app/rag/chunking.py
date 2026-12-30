"""Structure-aware chunking for approved policy bodies."""

from __future__ import annotations

import re
from dataclasses import dataclass

# Prefer clause-sized chunks so multi-currency sections retrieve independently.
TARGET_TOKENS = 70
CEILING_TOKENS = 120

_SENTENCE = re.compile(r"(?<=[.!?])\s+")
_SPLIT_NUMBERED = re.compile(r"(?=\d+\.\s)")
_NUMBERED_START = re.compile(r"^\d+\.\s")


@dataclass(frozen=True)
class DraftChunk:
    body: str
    part: int


def _token_count(text: str) -> int:
    return max(1, len(text.split()))


def _normalize_piece(text: str) -> str:
    piece = " ".join(text.split())
    if piece and not piece.endswith("."):
        piece += "."
    return piece


def chunk_policy_body(body: str, *, policy_id: str) -> list[DraftChunk]:
    """Split a policy body into clause-sized chunks.

    Numbered clauses (`1. …`) become their own chunks when present.
    Otherwise split on sentence boundaries under a small ceiling.
    """
    del policy_id  # reserved for future policy-specific strategies
    text = (body or "").strip()
    if not text:
        return []

    numbered_parts = [p.strip() for p in _SPLIT_NUMBERED.split(text) if p.strip()]
    numbered_clauses = [p for p in numbered_parts if _NUMBERED_START.match(p)]
    if len(numbered_clauses) >= 2:
        preamble_parts = [p for p in numbered_parts if not _NUMBERED_START.match(p)]
        preamble = " ".join(preamble_parts).strip()
        drafts: list[DraftChunk] = []
        for i, clause in enumerate(numbered_clauses):
            body_text = f"{preamble} {clause}".strip() if i == 0 and preamble else clause
            drafts.append(DraftChunk(body=_normalize_piece(body_text), part=i + 1))
        return drafts

    if _token_count(text) <= CEILING_TOKENS:
        return [DraftChunk(body=_normalize_piece(text), part=1)]

    sentences = [s.strip() for s in _SENTENCE.split(text) if s.strip()]
    chunks: list[DraftChunk] = []
    buf: list[str] = []
    buf_tokens = 0
    part = 1

    def flush() -> None:
        nonlocal buf, buf_tokens, part
        if not buf:
            return
        chunks.append(DraftChunk(body=_normalize_piece(" ".join(buf)), part=part))
        part += 1
        buf = []
        buf_tokens = 0

    for sentence in sentences:
        st = _token_count(sentence)
        if buf_tokens + st > CEILING_TOKENS and buf:
            flush()
        if buf_tokens + st > TARGET_TOKENS and buf:
            flush()
        buf.append(sentence)
        buf_tokens += st

    flush()
    if not chunks:
        return [DraftChunk(body=_normalize_piece(text), part=1)]
    return chunks
