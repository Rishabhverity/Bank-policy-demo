"""Add exercise_parts to lab_workspaces (the parts of an exercise the trainer switched on).

Revision ID: 0009_workspace_exercise_parts
Revises: 0008_workspace_exercise
Create Date: 2026-11-26
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

from app.config import get_settings

revision: str = "0009_workspace_exercise_parts"
down_revision: str | None = "0008_workspace_exercise"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SCHEMA = get_settings().db_schema


def upgrade() -> None:
    op.add_column(
        "lab_workspaces",
        sa.Column("exercise_parts", postgresql.ARRAY(sa.String()), nullable=False, server_default="{}"),
        schema=SCHEMA,
    )


def downgrade() -> None:
    op.drop_column("lab_workspaces", "exercise_parts", schema=SCHEMA)
