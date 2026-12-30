"""Add source_document to kb_chunks (ING-02 / FR-14).

Revision ID: 0007_kb_source_document
Revises: 0006_kb_indexes
Create Date: 2026-11-24
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from app.config import get_settings

revision: str = "0007_kb_source_document"
down_revision: str | None = "0006_kb_indexes"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SCHEMA = get_settings().db_schema


def upgrade() -> None:
    op.add_column(
        "kb_chunks",
        sa.Column("source_document", sa.String(length=256), nullable=False, server_default=""),
        schema=SCHEMA,
    )
    op.alter_column("kb_chunks", "source_document", server_default=None, schema=SCHEMA)


def downgrade() -> None:
    op.drop_column("kb_chunks", "source_document", schema=SCHEMA)
