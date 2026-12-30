"""Record the team lead's decision on a case.

Revision ID: 0002_case_decision
Revises: 0001_phase_a
Create Date: 2026-09-24
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from app.config import get_settings

revision: str = "0002_case_decision"
down_revision: str | None = "0001_phase_a"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SCHEMA = get_settings().db_schema  # BP_DB_SCHEMA


def upgrade() -> None:
    op.add_column("cases", sa.Column("decision_note", sa.Text(), nullable=True), schema=SCHEMA)
    op.add_column(
        "cases",
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        schema=SCHEMA,
    )


def downgrade() -> None:
    op.drop_column("cases", "decided_at", schema=SCHEMA)
    op.drop_column("cases", "decision_note", schema=SCHEMA)
