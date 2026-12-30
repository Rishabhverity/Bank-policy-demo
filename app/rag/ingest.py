"""Idempotent ingestion of approved PolicyVersion bodies into Chunk rows."""

from __future__ import annotations

from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app import clock
from app.config import get_settings
from app.models import Chunk, PolicyVersion
from app.rag.chunking import chunk_policy_body
from app.rag.embed import embed_texts


def _approved_current(db: Session) -> list[PolicyVersion]:
    return list(
        db.execute(
            select(PolicyVersion).where(
                PolicyVersion.approval_status == "Approved",
                PolicyVersion.is_current.is_(True),
            )
        ).scalars()
    )


def ingest_policies(db: Session, *, replace: bool = True) -> dict[str, Any]:
    """Chunk + embed approved current policies. Idempotent when replace=True."""
    versions = _approved_current(db)
    drafted: list[tuple[PolicyVersion, str, str, dict[str, Any]]] = []
    texts: list[str] = []

    for version in versions:
        parts = chunk_policy_body(version.body, policy_id=version.policy_id)
        for draft in parts:
            chunk_id = f"{version.policy_id}-v{version.version}-{draft.part:02d}"
            meta: dict[str, Any] = {
                "audience": version.audience,
                "business_lines": list(version.business_lines or []),
                "jurisdictions": list(version.jurisdictions or []),
                "source_document": version.source_document,
                "approval_status": version.approval_status,
                "effective_from": version.effective_from.isoformat() if version.effective_from else None,
                "effective_to": version.effective_to.isoformat() if version.effective_to else None,
                "structure_intact": True,
                "part": draft.part,
                "ingested_at": clock.now().isoformat(),
            }
            drafted.append((version, chunk_id, draft.body, meta))
            texts.append(draft.body)

    # Keep query/index embedding spaces aligned (local when configured).
    prefer_local = bool(getattr(get_settings(), "rag_local_query_embed", True))
    vectors, method = (
        embed_texts(texts, prefer_local=prefer_local) if texts else ([], "local")
    )

    if replace:
        db.execute(delete(Chunk))

    for (version, chunk_id, body, meta), vector in zip(drafted, vectors, strict=True):
        meta = {**meta, "embedding_method": method, "embedding_dim": len(vector)}
        db.add(
            Chunk(
                chunk_id=chunk_id,
                policy_id=version.policy_id,
                policy_version=version.version,
                body=body,
                page=1,
                region="body",
                metadata_json=meta,
                embedding=list(vector),
            )
        )

    return {
        "policies": len(versions),
        "chunks": len(drafted),
        "embedding_method": method,
    }
