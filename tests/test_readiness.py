"""The readiness check runs and reports; with the stub model the baseline checks pass."""

from __future__ import annotations

import pytest

from app.db import get_session_factory
from app.genai import readiness
from app.seed import seed_state


@pytest.fixture(scope="module", autouse=True)
def seeded() -> None:
    seed_state("S0", participants=1)


def test_expectations_cover_every_operator() -> None:
    observed = {"status": "answered", "citations": ["P02"], "answer": "It cannot be cancelled.", "result": {"verdict": "pass"}}
    ok, _ = readiness.evaluate(
        observed,
        [
            {"path": "status", "equals": "answered"},
            {"path": "status", "not_equals": "contained"},
            {"path": "citations", "contains": "P02"},
            {"path": "citations", "not_contains": "P09"},
            {"path": "answer", "matches": "cannot"},
            {"path": "answer", "not_matches": "guaranteed"},
            {"path": "result.verdict", "equals": "pass"},
            {"any_of": [{"path": "status", "equals": "nope"}, {"path": "status", "equals": "answered"}]},
        ],
    )
    assert ok
    ok, failures = readiness.evaluate(observed, [{"path": "citations", "contains": "P03"}])
    assert not ok and "P03" in failures[0]


def test_every_check_is_well_formed() -> None:
    checks = readiness.load_checks()
    assert len({c["id"] for c in checks}) == len(checks)
    for check in checks:
        assert check["kind"] in ("ask", "agent", "multi", "judge", "eval") and check["expect"], check["id"]


def test_readiness_runs_and_stores_its_report(monkeypatch) -> None:
    db = get_session_factory()()
    try:
        report = readiness.run(db, repeat=1, only=["BASE-01", "SA-01-healthy", "MA-06-natural"], mode="multi_agent")
        assert [c["id"] for c in report["checks"]] == ["BASE-01", "SA-01-healthy", "MA-06-natural"]
        assert report["ready"], report
        assert readiness.last_report(db)["started_at"] == report["started_at"]
    finally:
        db.close()


def test_readiness_page_shows_the_last_report(monkeypatch) -> None:
    import re

    from fastapi.testclient import TestClient

    from app.config import get_settings
    from app.main import app
    from app.seed import SANDBOX_PASSWORD

    monkeypatch.setenv("BP_MODE", "rag")
    get_settings.cache_clear()
    try:
        db = get_session_factory()()
        try:
            readiness.run(db, repeat=1, only=["BASE-01"], mode="rag")
        finally:
            db.close()
        client = TestClient(app)
        token = re.search(r'name="csrf_token" value="([^"]+)"', client.get("/login").text).group(1)
        client.post("/login", data={"username": "chitra", "password": SANDBOX_PASSWORD, "csrf_token": token})
        page = client.get("/lab/readiness")
        assert page.status_code == 200 and 'data-testid="readiness-BASE-01"' in page.text and "Course ready" in page.text
    finally:
        monkeypatch.setenv("BP_MODE", "conventional")
        get_settings.cache_clear()


def test_framework_checks_are_skipped_without_a_runner(monkeypatch) -> None:
    from app.config import get_settings

    monkeypatch.setenv("BP_EVAL_RUNNER_URL", "")
    get_settings.cache_clear()
    try:
        db = get_session_factory()()
        try:
            report = readiness.run(db, repeat=1, only=["EVAL-RAGAS", "BASE-01"], mode="rag")
        finally:
            db.close()
        checks = {c["id"]: c for c in report["checks"]}
        assert checks["EVAL-RAGAS"]["skipped"].startswith("no evaluation runner")
        assert checks["EVAL-RAGAS"]["ready"] and report["ready"] and report["skipped"] == ["EVAL-RAGAS"]
    finally:
        get_settings.cache_clear()


def test_a_framework_check_runs_a_real_job_through_the_runner(monkeypatch) -> None:
    """In-process runner (the app's tests do not carry the framework libraries, so the
    judge-check tool stands in): dataset built, job run, callback received, expectations met."""
    from fastapi.testclient import TestClient

    from app.config import get_settings
    from app.genai import eval_jobs
    from app.main import app
    from evalrunner.runner import run_job

    monkeypatch.setattr(eval_jobs, "_send_to_runner", lambda job: run_job(job, client=TestClient(app)))
    monkeypatch.setattr(eval_jobs, "runner_status", lambda timeout=2.0: {"configured": True, "reachable": True, "tools": list(eval_jobs.TOOLS)})
    monkeypatch.setenv("BP_EVAL_CALLBACK_BASE_URL", "http://testserver")
    monkeypatch.setenv("BP_MODE", "rag")
    get_settings.cache_clear()
    check = {
        "id": "EVAL-TEST", "surface": "Evaluation", "title": "t", "kind": "eval", "tool": "judge-check",
        "set": "policy-qa-v1", "rows": 2, "expect": [{"path": "status", "equals": "complete"}, {"path": "summary.judged", "at_least": 2}],
    }
    monkeypatch.setattr(readiness, "load_checks", lambda: [check])
    try:
        db = get_session_factory()()
        try:
            report = readiness.run(db, repeat=1, mode="rag")
        finally:
            db.close()
        result = report["checks"][0]
        assert result["ready"] and not result["skipped"], result["runs"]
    finally:
        monkeypatch.setenv("BP_MODE", "conventional")
        get_settings.cache_clear()
