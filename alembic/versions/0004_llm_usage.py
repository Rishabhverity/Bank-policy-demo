"""Per-call model usage ledger for billing (tokens per candidate).

Revision ID: 0004_llm_usage
Revises: 0003_genai_training
Create Date: 2026-10-08
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from app.config import get_settings

revision: str = "0004_llm_usage"
down_revision: str | None = "0003_genai_training"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SCHEMA = get_settings().db_schema  # BP_DB_SCHEMA


def upgrade() -> None:
    op.create_table(
        "llm_usage",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("business_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("user_id", sa.String(length=32), nullable=False),
        sa.Column("run_id", sa.String(length=32), nullable=True),
        sa.Column("request_id", sa.String(length=64), nullable=True),
        sa.Column("purpose", sa.String(length=48), nullable=False),
        sa.Column("call_type", sa.String(length=16), nullable=False),
        sa.Column("provider", sa.String(length=32), nullable=False),
        sa.Column("model", sa.String(length=128), nullable=False),
        sa.Column("attempt", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("prompt_tokens", sa.Integer(), nullable=False),
        sa.Column("completion_tokens", sa.Integer(), nullable=False),
        sa.Column("total_tokens", sa.Integer(), nullable=False),
        sa.Column("usage_source", sa.String(length=16), nullable=False),
        sa.Column("latency_ms", sa.Float(), nullable=True),
        sa.Column("cost_usd", sa.Numeric(14, 8), nullable=False),
        sa.Column("rate_card", sa.String(length=64), nullable=False),
        sa.Column("detail", sa.String(length=256), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_llm_usage")),
        schema=SCHEMA,
    )
    op.create_index("ix_llm_usage_user_at", "llm_usage", ["user_id", "at"], schema=SCHEMA)
    op.create_index("ix_llm_usage_run_id", "llm_usage", ["run_id"], schema=SCHEMA)


def downgrade() -> None:
    op.drop_index("ix_llm_usage_run_id", "llm_usage", schema=SCHEMA)
    op.drop_index("ix_llm_usage_user_at", "llm_usage", schema=SCHEMA)
    op.drop_table("llm_usage", schema=SCHEMA)
