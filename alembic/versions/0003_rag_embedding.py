"""Add chunk embedding column for Policy RAG vector retrieval.

Uses float[] so local (64-d) and gateway (variable-d) embeddings both fit.
Cosine similarity is computed in-app; lexical fallback remains when empty.

Revision ID: 0003_rag_embedding
Revises: 0002_case_decision
Create Date: 2026-10-09
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0003_rag_embedding"
down_revision: str | None = "0002_case_decision"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SCHEMA = "bankpolicy"


def upgrade() -> None:
    op.add_column(
        "chunks",
        sa.Column("embedding", postgresql.ARRAY(sa.Float()), nullable=True),
        schema=SCHEMA,
    )


def downgrade() -> None:
    op.drop_column("chunks", "embedding", schema=SCHEMA)
