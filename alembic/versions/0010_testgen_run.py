"""Store test-case generator runs, including blocked notes and cache hits.

Revision ID: 0010_testgen_run
Revises: 0009_workspace_exercise_parts
Create Date: 2026-12-11
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

from app.config import get_settings

revision: str = "0010_testgen_run"
down_revision: str | None = "0009_workspace_exercise_parts"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SCHEMA = get_settings().db_schema


def upgrade() -> None:
    op.create_table(
        "testgen_runs",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("user_id", sa.String(length=32), nullable=False),
        sa.Column("exercise_id", sa.String(length=32), nullable=False),
        sa.Column("n", sa.Integer(), nullable=False),
        sa.Column("kinds", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("note", sa.Text(), nullable=False),
        sa.Column("request_key", sa.String(length=64), nullable=False),
        sa.Column("rows", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("cached", sa.Boolean(), nullable=False),
        sa.Column("prompt_tokens", sa.Integer(), nullable=False),
        sa.Column("completion_tokens", sa.Integer(), nullable=False),
        sa.Column("cost", sa.Numeric(14, 8), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_testgen_runs")),
        schema=SCHEMA,
    )
    op.create_index("ix_testgen_runs_user_id", "testgen_runs", ["user_id"], schema=SCHEMA)
    op.create_index("ix_testgen_runs_request_key", "testgen_runs", ["request_key"], schema=SCHEMA)


def downgrade() -> None:
    op.drop_index("ix_testgen_runs_request_key", table_name="testgen_runs", schema=SCHEMA)
    op.drop_index("ix_testgen_runs_user_id", table_name="testgen_runs", schema=SCHEMA)
    op.drop_table("testgen_runs", schema=SCHEMA)
