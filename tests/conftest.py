"""Shared pytest setup.

Pin BP_FIXED_NOW so business-clock-dependent seed data and rules stay
deterministic. Local/UI .env leaves FIXED_NOW empty for a live clock.

Tests never touch the application's own database. They run against a separate
test database — BP_TEST_DATABASE_URL, or the application URL with "_test" appended
to the database name — which is created and migrated here. The app database holds
the billing ledger (llm_usage), and test runs must never write into it.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

# Must run before app.config.get_settings is first resolved by test imports.
os.environ["BP_FIXED_NOW"] = "2026-10-01T09:00:00+05:30"
# Tests never depend on a running model: the deterministic stub stands in for it.
os.environ["BP_LLM_PROVIDER"] = "stub"
os.environ.setdefault("BP_MODE", "conventional")
os.environ["BP_ENVIRONMENT"] = "development"
# Fault visibility for participants is tested on its own (test_show_faults); the rest of
# the suite expects the course-build default, whatever the local .env says.
os.environ["BP_SHOW_FAULTS"] = "true"
# Quotas are exercised by their own tests; the rest of the suite runs unlimited.
for _quota in ("BP_QUOTA_TOKENS_PER_DAY", "BP_QUOTA_TOKENS_TOTAL"):
    os.environ.pop(_quota, None)
# Tests start many jobs whose stand-in runner never reports back; the per-person cap on
# running jobs is exercised by its own test.
os.environ["BP_EVAL_MAX_RUNNING_JOBS"] = "0"

from app.config import Settings, get_settings  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


def _test_database_url() -> str:
    app_url = make_url(Settings().database_url)  # type: ignore[call-arg]
    explicit = os.environ.get("BP_TEST_DATABASE_URL")
    url = make_url(explicit) if explicit else app_url.set(database=f"{app_url.database}_test")
    if (url.host, url.port, url.database) == (app_url.host, app_url.port, app_url.database):
        raise RuntimeError("BP_TEST_DATABASE_URL must differ from BP_DATABASE_URL: tests would write into the billing ledger.")
    return url.render_as_string(hide_password=False)


def _create_database(url: str) -> None:
    target = make_url(url)
    admin = create_engine(target.set(database="postgres"), isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as conn:
            exists = conn.execute(text("SELECT 1 FROM pg_database WHERE datname = :n"), {"n": target.database}).scalar()
            if not exists:
                conn.execute(text(f'CREATE DATABASE "{target.database}"'))
    finally:
        admin.dispose()


TEST_DATABASE_URL = _test_database_url()
_create_database(TEST_DATABASE_URL)
os.environ["BP_DATABASE_URL"] = TEST_DATABASE_URL
_migrated = subprocess.run([sys.executable, "bp.py", "migrate"], cwd=ROOT, env=os.environ.copy(), capture_output=True, text=True)
if _migrated.returncode != 0:
    raise RuntimeError(f"migrating the test database failed:\n{_migrated.stdout}\n{_migrated.stderr}")

get_settings.cache_clear()
