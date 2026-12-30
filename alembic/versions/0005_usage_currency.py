"""Usage ledger: cost in a configurable billing currency.

Revision ID: 0005_usage_currency
Revises: 0004_llm_usage
Create Date: 2026-10-08
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from app.config import get_settings

revision: str = "0005_usage_currency"
down_revision: str | None = "0004_llm_usage"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SCHEMA = get_settings().db_schema  # BP_DB_SCHEMA


def upgrade() -> None:
    op.alter_column("llm_usage", "cost_usd", new_column_name="cost", schema=SCHEMA)
    # Rows written before this revision were priced in USD.
    op.add_column("llm_usage", sa.Column("currency", sa.String(length=8), nullable=False, server_default="USD"), schema=SCHEMA)
    op.alter_column("llm_usage", "usage_source", type_=sa.String(length=24), schema=SCHEMA)


def downgrade() -> None:
    op.alter_column("llm_usage", "usage_source", type_=sa.String(length=16), schema=SCHEMA)
    op.drop_column("llm_usage", "currency", schema=SCHEMA)
    op.alter_column("llm_usage", "cost", new_column_name="cost_usd", schema=SCHEMA)
