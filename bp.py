"""CLI entrypoint: bp migrate | seed | reset | capabilities | export-requirements."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import click
import yaml
from alembic import command
from alembic.config import Config

from app.config import get_settings
from app.db import ensure_schema, get_engine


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
        f"{result['transfers']} transfers, {result['cases']} cases, "
        f"{result['policies']} policies"
    )


@cli.command("reset")
@click.option("--state", default="S0", show_default=True)
def reset(state: str) -> None:
    """Drop schema content and reseed (Phase 2+)."""
    click.echo(f"reset --state {state}: not implemented until Phase 2")
    sys.exit(1)


@cli.command("capabilities")
def capabilities() -> None:
    """Print package.yaml as JSON."""
    path = Path("package.yaml")
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    click.echo(json.dumps(data, indent=2))


@cli.command("export-requirements")
@click.option("--out", default="aut/requirements.json", show_default=True)
def export_requirements(out: str) -> None:
    """Write requirements.json (stub until conventional stories are wired)."""
    payload = {
        "mode": "conventional",
        "stories": [],
        "note": "User stories US-1 to US-5 are added with Phase A acceptance.",
    }
    out_path = Path(out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    click.echo(f"wrote {out_path}")


@cli.command("db-ping")
def db_ping() -> None:
    """Verify database connectivity."""
    from sqlalchemy import text

    engine = get_engine()
    with engine.connect() as conn:
        conn.execute(text("SELECT 1"))
    click.echo("database ok")


if __name__ == "__main__":
    cli()
