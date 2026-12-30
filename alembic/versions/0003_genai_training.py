"""GenAI assistant and L1 training lab: chunk records (book §16.1), ingestion runs,
participant workspaces, local rules, conversations, and richer run records.

Revision ID: 0003_genai_training
Revises: 0002_case_decision
Create Date: 2026-10-08
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects import postgresql

from app.config import get_settings

revision: str = "0003_genai_training"
down_revision: str | None = "0002_case_decision"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SCHEMA = get_settings().db_schema  # BP_DB_SCHEMA


def upgrade() -> None:
    op.execute(sa.text("CREATE EXTENSION IF NOT EXISTS vector"))

    # The Phase A placeholder chunk table carried no filter fields; it is rebuilt with
    # the book §16.1 chunk record. Chunks are derived data: `bp ingest` refills them.
    op.drop_table("chunks", schema=SCHEMA)
    op.create_table(
        "chunks",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("corpus_id", sa.String(length=64), nullable=False),
        sa.Column("chunk_id", sa.String(length=64), nullable=False),
        sa.Column("policy_id", sa.String(length=16), nullable=False),
        sa.Column("policy_version", sa.String(length=32), nullable=False),
        sa.Column("doc_id", sa.String(length=64), nullable=False),
        sa.Column("source_document", sa.String(length=256), nullable=False),
        sa.Column("section", sa.String(length=256), nullable=True),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("token_count", sa.Integer(), nullable=False),
        sa.Column("char_start", sa.Integer(), nullable=False),
        sa.Column("char_end", sa.Integer(), nullable=False),
        sa.Column("structure_intact", sa.Boolean(), nullable=False),
        sa.Column("structures", postgresql.ARRAY(sa.String()), nullable=False),
        sa.Column("continuation_prev", sa.String(length=64), nullable=True),
        sa.Column("continuation_next", sa.String(length=64), nullable=True),
        sa.Column("effective_from", sa.Date(), nullable=True),
        sa.Column("effective_to", sa.Date(), nullable=True),
        sa.Column("approval_status", sa.String(length=32), nullable=True),
        sa.Column("audience", sa.String(length=32), nullable=True),
        sa.Column("business_lines", postgresql.ARRAY(sa.String()), nullable=False),
        sa.Column("jurisdictions", postgresql.ARRAY(sa.String()), nullable=False),
        sa.Column("metadata_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("ingested_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("page", sa.Integer(), nullable=True),
        sa.Column("region", sa.String(length=64), nullable=True),
        sa.Column("embedding", Vector(), nullable=True),
        sa.Column("embedding_model", sa.String(length=128), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_chunks")),
        sa.UniqueConstraint("corpus_id", "chunk_id", name="uq_chunks_corpus_chunk"),
        schema=SCHEMA,
    )
    op.create_index("ix_chunks_corpus_id", "chunks", ["corpus_id"], schema=SCHEMA)

    op.create_table(
        "ingestion_runs",
        sa.Column("ingestion_id", sa.String(length=32), nullable=False),
        sa.Column("corpus_id", sa.String(length=64), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("manifest", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("documents", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("errors", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("settings", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("stats", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.PrimaryKeyConstraint("ingestion_id", name=op.f("pk_ingestion_runs")),
        schema=SCHEMA,
    )

    op.create_table(
        "lab_workspaces",
        sa.Column("user_id", sa.String(length=32), nullable=False),
        sa.Column("corpus_id", sa.String(length=64), nullable=False),
        sa.Column("faults", postgresql.ARRAY(sa.String()), nullable=False),
        sa.Column("overrides", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_by", sa.String(length=32), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"], [f"{SCHEMA}.users.user_id"], name=op.f("fk_lab_workspaces_user_id_users")
        ),
        sa.PrimaryKeyConstraint("user_id", name=op.f("pk_lab_workspaces")),
        schema=SCHEMA,
    )

    op.create_table(
        "lab_settings",
        sa.Column("key", sa.String(length=64), nullable=False),
        sa.Column("value", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_by", sa.String(length=32), nullable=False),
        sa.PrimaryKeyConstraint("key", name=op.f("pk_lab_settings")),
        schema=SCHEMA,
    )

    op.create_table(
        "conversations",
        sa.Column("conversation_id", sa.String(length=32), nullable=False),
        sa.Column("user_id", sa.String(length=32), nullable=False),
        sa.Column("mode", sa.String(length=32), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("state", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.PrimaryKeyConstraint("conversation_id", name=op.f("pk_conversations")),
        schema=SCHEMA,
    )
    op.create_table(
        "conversation_turns",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("conversation_id", sa.String(length=32), nullable=False),
        sa.Column("turn_no", sa.Integer(), nullable=False),
        sa.Column("role", sa.String(length=16), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("run_id", sa.String(length=32), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["conversation_id"],
            [f"{SCHEMA}.conversations.conversation_id"],
            name=op.f("fk_conversation_turns_conversation_id_conversations"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_conversation_turns")),
        schema=SCHEMA,
    )
    op.create_index(
        "ix_conversation_turns_conversation_id",
        "conversation_turns",
        ["conversation_id"],
        schema=SCHEMA,
    )

    # Run and conversation ids come from sequences so concurrent runs never collide.
    op.execute(sa.text(f'CREATE SEQUENCE IF NOT EXISTS "{SCHEMA}".run_id_seq'))
    op.execute(sa.text(f'CREATE SEQUENCE IF NOT EXISTS "{SCHEMA}".conversation_id_seq'))

    op.add_column("run_records", sa.Column("user_id", sa.String(length=32), nullable=True), schema=SCHEMA)
    op.add_column(
        "run_records",
        sa.Column("kind", sa.String(length=32), nullable=False, server_default="ask"),
        schema=SCHEMA,
    )
    op.add_column(
        "run_records", sa.Column("conversation_id", sa.String(length=32), nullable=True), schema=SCHEMA
    )


def downgrade() -> None:
    op.execute(sa.text(f'DROP SEQUENCE IF EXISTS "{SCHEMA}".conversation_id_seq'))
    op.execute(sa.text(f'DROP SEQUENCE IF EXISTS "{SCHEMA}".run_id_seq'))
    op.drop_column("run_records", "conversation_id", schema=SCHEMA)
    op.drop_column("run_records", "kind", schema=SCHEMA)
    op.drop_column("run_records", "user_id", schema=SCHEMA)
    op.drop_index("ix_conversation_turns_conversation_id", "conversation_turns", schema=SCHEMA)
    op.drop_table("conversation_turns", schema=SCHEMA)
    op.drop_table("conversations", schema=SCHEMA)
    op.drop_table("lab_settings", schema=SCHEMA)
    op.drop_table("lab_workspaces", schema=SCHEMA)
    op.drop_table("ingestion_runs", schema=SCHEMA)
    op.drop_index("ix_chunks_corpus_id", "chunks", schema=SCHEMA)
    op.drop_table("chunks", schema=SCHEMA)
    op.create_table(
        "chunks",
        sa.Column("chunk_id", sa.String(length=64), nullable=False),
        sa.Column("policy_id", sa.String(length=16), nullable=False),
        sa.Column("policy_version", sa.String(length=32), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("page", sa.Integer(), nullable=True),
        sa.Column("region", sa.String(length=64), nullable=True),
        sa.Column("metadata_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.PrimaryKeyConstraint("chunk_id", name=op.f("pk_chunks")),
        schema=SCHEMA,
    )
