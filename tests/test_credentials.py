"""Deployments give every account its own password, stable across reseeds."""

from __future__ import annotations

import csv
import os
import stat

import pytest

from app.auth import authenticate
from app.config import get_settings
from app.db import get_session_factory
from app.seed import SANDBOX_PASSWORD, seed_state


@pytest.fixture
def generated(monkeypatch, tmp_path):
    path = tmp_path / "credentials.csv"
    monkeypatch.setenv("BP_PASSWORDS", "generated")
    monkeypatch.setenv("BP_CREDENTIALS_FILE", str(path))
    get_settings.cache_clear()
    yield path
    monkeypatch.delenv("BP_PASSWORDS")
    monkeypatch.delenv("BP_CREDENTIALS_FILE")
    get_settings.cache_clear()
    seed_state("S0", participants=2)  # back to the sandbox password for the other tests


def _passwords(path) -> dict[str, str]:
    with path.open(newline="") as handle:
        return {row["username"]: row["password"] for row in csv.DictReader(handle)}


def test_each_account_gets_its_own_password(generated) -> None:
    result = seed_state("S0", participants=3)
    assert result["credentials_file"] == str(generated)
    assert stat.S_IMODE(os.stat(generated).st_mode) == 0o600
    issued = _passwords(generated)
    assert {"asha", "ben", "chitra", "p01", "p02", "p03"} <= set(issued)
    assert len(set(issued.values())) == len(issued) and SANDBOX_PASSWORD not in issued.values()
    db = get_session_factory()()
    try:
        assert authenticate(db, "p01", issued["p01"]) is not None
        assert authenticate(db, "p01", issued["p02"]) is None
        assert authenticate(db, "p01", SANDBOX_PASSWORD) is None
    finally:
        db.close()


def test_a_reseed_keeps_the_issued_passwords(generated) -> None:
    seed_state("S0", participants=2)
    first = _passwords(generated)
    seed_state("S0", participants=3)  # a reseed that also adds a participant
    second = _passwords(generated)
    assert {k: second[k] for k in first} == first and "p03" in second


def test_production_defaults_to_generated_passwords(monkeypatch) -> None:
    from app import credentials

    monkeypatch.setenv("BP_ENVIRONMENT", "production")
    get_settings.cache_clear()
    try:
        assert credentials.generated()
    finally:
        monkeypatch.setenv("BP_ENVIRONMENT", "development")
        get_settings.cache_clear()
    assert not credentials.generated()


def test_production_refuses_unsafe_settings(monkeypatch) -> None:
    from app.main import unsafe_production_settings

    monkeypatch.setenv("BP_ENVIRONMENT", "production")
    monkeypatch.setenv("BP_MODE", "rag")
    monkeypatch.setenv("BP_SECRET_KEY", "dev-secret-change-me")
    monkeypatch.setenv("BP_PASSWORDS", "sandbox")
    get_settings.cache_clear()
    try:
        problems = " ".join(unsafe_production_settings(get_settings()))
        assert "BP_SECRET_KEY" in problems and "stub" in problems and "BP_PASSWORDS" in problems
        monkeypatch.setenv("BP_SECRET_KEY", "x" * 40)
        monkeypatch.setenv("BP_LLM_PROVIDER", "openai")
        monkeypatch.delenv("BP_PASSWORDS")
        get_settings.cache_clear()
        assert unsafe_production_settings(get_settings()) == []
    finally:
        for key, value in (("BP_ENVIRONMENT", "development"), ("BP_MODE", "conventional"), ("BP_LLM_PROVIDER", "stub")):
            monkeypatch.setenv(key, value)
        get_settings.cache_clear()


def test_background_jobs_left_running_are_marked_interrupted() -> None:
    from app import clock
    from app.genai import jobs
    from app.models import RunRecord

    db = get_session_factory()()
    try:
        db.add(RunRecord(run_id="RUN-INT-1", request_id="t", mode="rag", created_at=clock.now(), user_id="USR-101", kind="repeat", payload={"status": "running"}))
        db.commit()
        assert jobs.mark_interrupted() >= 1
        db.expire_all()
        record = db.get(RunRecord, "RUN-INT-1")
        assert record.payload["status"] == "interrupted" and "restarted" in record.payload["interrupted_reason"]
        db.delete(record)
        db.commit()
    finally:
        db.close()
