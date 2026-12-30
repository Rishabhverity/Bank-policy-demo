"""Add exercise_id to lab_workspaces (the B1 exercise a participant selected).

Revision ID: 0008_workspace_exercise
Revises: 0007_kb_source_document
Create Date: 2026-11-25
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from app.config import get_settings

revision: str = "0008_workspace_exercise"
down_revision: str | None = "0007_kb_source_document"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SCHEMA = get_settings().db_schema


def upgrade() -> None:
    op.add_column("lab_workspaces", sa.Column("exercise_id", sa.String(length=32), nullable=True), schema=SCHEMA)


def downgrade() -> None:
    op.drop_column("lab_workspaces", "exercise_id", schema=SCHEMA)
