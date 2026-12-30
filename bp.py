"""CLI entrypoint: bp migrate | seed | reset | ingest | capabilities | export-requirements."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import click
import yaml
from alembic import command
from alembic.config import Config
from sqlalchemy import text

from app.config import get_settings
from app.db import Base, ensure_schema, get_engine, get_session_factory


def _alembic_config() -> Config:
    settings = get_settings()
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", settings.database_url)
    return cfg


@click.group()
def cli() -> None:
    """BankPolicy Copilot operations."""


@cli.command("migrate")
def migrate() -> None:
    """Apply Alembic migrations to head."""
    ensure_schema()
    command.upgrade(_alembic_config(), "head")
    click.echo("migrations at head")


@cli.command("seed")
@click.option("--state", default="S0", show_default=True)
def seed(state: str) -> None:
    """Seed a named state. Idempotent."""
    from app.seed import seed_state

    try:
        result = seed_state(state)
    except ValueError as exc:
        click.echo(str(exc))
        sys.exit(1)
    click.echo(
        f"seeded state {state}: "
        f"{result['users_created']} users created, {result['users_updated']} refreshed, "
        f"{result['customers']} customers, {result['accounts']} accounts, "
        f"{result['transfers']} transfers, {result['checks']} eligibility checks, "
        f"{result['cases']} cases, {result['policies']} policies, "
        f"{result['policy_versions']} policy versions, {result['templates']} templates, "
        f"{result.get('chunks', 0)} chunks, "
        f"{result.get('audit', 0)} audit entries, "
        f"{result['pruned']} rows pruned"
    )


@cli.command("reset")
@click.option("--state", default="S0", show_default=True)
def reset(state: str) -> None:
    """Drop schema content and reseed the named state."""
    from app.seed import KNOWN_STATES, seed_state

    if state not in KNOWN_STATES:
        click.echo(f"Unknown state {state!r}; expected one of {list(KNOWN_STATES)}")
        sys.exit(1)

    ensure_schema()
    settings = get_settings()
    engine = get_engine()
    schema = settings.db_schema

    # Ensure tables exist, then truncate every application table.
    Base.metadata.create_all(bind=engine)
    session = get_session_factory()()
    try:
        tables = list(reversed(Base.metadata.sorted_tables))
        for table in tables:
            session.execute(text(f'TRUNCATE TABLE "{schema}"."{table.name}" CASCADE'))
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()

    result = seed_state(state)
    click.echo(
        f"reset to {state}: "
        f"{result['customers']} customers, {result['transfers']} transfers, "
        f"{result['cases']} cases, {result.get('chunks', 0)} chunks"
    )


@cli.command("capabilities")
def capabilities() -> None:
    """Print package.yaml as JSON, with live mode and active training defects."""
    from app.config import get_settings
    from app.defects import capabilities_payload

    path = Path("package.yaml")
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    settings = get_settings()
    data["runtime"] = {
        "mode": settings.mode,
        "state": settings.state,
        "training_defects": capabilities_payload(),
    }
    click.echo(json.dumps(data, indent=2))


@cli.command("export-requirements")
@click.option("--out", default="aut/requirements.json", show_default=True)
def export_requirements(out: str) -> None:
    """Write requirements.json for conventional mode stories US-1 to US-5."""
    payload = {
        "mode": "conventional",
        "stories": [
            {
                "id": "US-1",
                "title": "View a transfer and what can be done with it.",
                "criteria": ["AC-1", "AC-2", "AC-3", "AC-4"],
            },
            {
                "id": "US-2",
                "title": "Cancel a transfer.",
                "criteria": ["AC-5", "AC-6", "AC-7"],
            },
            {
                "id": "US-3",
                "title": "Recover a settled transfer.",
                "criteria": ["AC-8", "AC-9", "AC-10", "AC-11"],
            },
            {
                "id": "US-4",
                "title": "Escalate suspected fraud.",
                "criteria": ["AC-12", "AC-13", "AC-14"],
            },
            {
                "id": "US-5",
                "title": "Inform the customer and consult policy.",
                "criteria": ["AC-15", "AC-16", "AC-17"],
            },
        ],
    }
    out_path = Path(out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    click.echo(f"wrote {out_path}")


@cli.command("db-ping")
def db_ping() -> None:
    """Verify database connectivity."""
    engine = get_engine()
    with engine.connect() as conn:
        conn.execute(text("SELECT 1"))
    click.echo("database ok")


@cli.command("ingest")
def ingest() -> None:
    """Chunk + embed approved current policies into the chunks table (idempotent)."""
    from app.rag.ingest import ingest_policies

    session = get_session_factory()()
    try:
        result = ingest_policies(session, replace=True)
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
    click.echo(
        f"ingested {result['chunks']} chunks from {result['policies']} policies "
        f"(embeddings={result['embedding_method']})"
    )


if __name__ == "__main__":
    cli()
