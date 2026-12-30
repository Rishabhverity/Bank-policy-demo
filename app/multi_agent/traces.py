"""Helpers for multi-agent run traces / eval export."""

from __future__ import annotations

from typing import Any


def slim_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Drop bulky evidence bodies for eval fixtures."""
    out = {k: v for k, v in payload.items() if k != "evidence"}
    out["evidence_chunk_ids"] = [
        c.get("chunk_id") for c in (payload.get("evidence") or []) if isinstance(c, dict)
    ]
    return out
