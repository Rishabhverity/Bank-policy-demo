"""Shared repeat runner (HO-6.5): fresh conversation per run, live retrieval, evidence,
pinned configuration, and the run-page block."""

from __future__ import annotations

import re
import uuid

import pytest
from fastapi.testclient import TestClient

from app.auth import SessionUser
from app.config import get_settings
from app.db import get_session_factory
from app.genai import repeat_runner, workspace
from app.genai.repeat_runner import RepeatCase
from app.main import app
from app.models import RunRecord, User
from app.seed import SANDBOX_PASSWORD, seed_state

B01 = "A €5,000 international transfer sent yesterday is finally settled. Can it be cancelled?"
R4_B01 = (
    "Case note from the call centre. The customer has held a current account for several years and usually "
    "visits the branch near the railway station. Today they called with a question that the employee typed in "
    f"as follows: {B01} After that, the customer talked about a holiday they are planning next spring."
)
CSRF_PATTERN = re.compile(r'name="csrf_token" value="([^"]+)"')


@pytest.fixture(scope="module", autouse=True)
def seeded() -> None:
    seed_state("S0", participants=2)


@pytest.fixture
def db():
    session = get_session_factory()()
    yield session
    session.close()


@pytest.fixture
def p01(db) -> SessionUser:
    user = SessionUser.from_model(db.get(User, "USR-101"))
    workspace.reset_workspace(db, user, user.user_id)
    return user


def _rid() -> str:
    return f"t-{uuid.uuid4().hex[:8]}"


def test_each_run_is_a_new_conversation_with_its_own_run(db, p01) -> None:
    job_id = repeat_runner.start(
        db, p01, exercise_id="HO-6.5.3", cases=[RepeatCase("B01", B01)], runs_per_case=3,
        request_id=_rid(), mode="rag", background=False,
    )
    db.expire_all()
    job = repeat_runner.job(db, p01, job_id)
    assert job["status"] == "complete" and job["done"] == job["total"] == 3
    runs = job["cases"][0]["runs"]
    assert [r["n"] for r in runs] == [1, 2, 3]
    assert len({r["run_id"] for r in runs}) == 3
    assert len({r["conversation_id"] for r in runs}) == 3
    for r in runs:
        record = db.get(RunRecord, r["run_id"])
        assert record.kind == "ask"
        assert record.payload["repeat_set"] == {"job_id": job_id, "case_id": "B01", "n": r["n"], "tags": {}}
        # Live retrieval: the run was not given frozen evidence.
        retrieve = next(s for s in record.payload["spans"] if s.get("stage") == "retrieve" or s.get("name") == "retrieve")
        assert (retrieve.get("produced") or {}).get("frozen") is False
        assert r["retrieved_ids"], "retrieval ran"
        assert isinstance(r["format_ok"], bool) and isinstance(r["marker_ok"], bool)


def test_variation_retrieves_on_its_own_text(db, p01) -> None:
    job_id = repeat_runner.start(
        db, p01, exercise_id="HO-6.5.4",
        cases=[RepeatCase("B01", B01), RepeatCase("R4-B01", R4_B01, {"variation": "R4", "base": "B01"})],
        runs_per_case=1, request_id=_rid(), mode="rag", background=False,
    )
    db.expire_all()
    job = repeat_runner.job(db, p01, job_id)
    by_case = {c["case_id"]: c for c in job["cases"]}
    assert by_case["R4-B01"]["tags"] == {"variation": "R4", "base": "B01"}
    r4_run = db.get(RunRecord, by_case["R4-B01"]["runs"][0]["run_id"])
    assert r4_run.payload["question"] == R4_B01


def test_pinned_configuration_rows_and_changes(db, p01) -> None:
    ctx = workspace.build_context(db, p01)
    pinned = repeat_runner.pinned_configuration(ctx, db)
    # HO-6.5.3 Input A, Pinned configuration A2:A7 (A8 Scoring rule version and A9 Date
    # are added by the exercise: app.genai.ho65.workbook_pinned).
    assert list(pinned) == [
        "App release",
        "Model and version tag",
        "Sampling settings (temperature, top-p, seed if any)",
        "Prompt version",
        "Index version (corpus and chunking)",
        "Fault switches",
    ]
    assert pinned["Fault switches"] == "Healthy baseline (none)"
    assert pinned["Prompt version"].startswith("BPC-SYS v")
    # Index row: the ingestion in use and its chunking policy (F06).
    assert re.search(r"rev \d+ · ING-\d+ · chunks \d+/\d+ tokens", pinned["Index version (corpus and chunking)"])
    changed = dict(pinned, **{"Fault switches": "RAG-11.model_memory"})
    assert repeat_runner.configuration_changes(pinned, changed) == [
        "Fault switches: Healthy baseline (none) → RAG-11.model_memory"
    ]
    from app import clock

    assert repeat_runner.pinned_from_record(ctx.record(), db=db, at=clock.now()) == pinned
    # Without a database the index row says chunking was not recorded.
    assert "chunking not recorded" in repeat_runner.pinned_from_record(ctx.record())["Index version (corpus and chunking)"]


def test_overrides_fold_into_fault_switches() -> None:
    record = {"profile": {}, "corpus_id": "live", "faults_active": [], "overrides": {"top_k": 3}}
    assert repeat_runner.pinned_from_record(record)["Fault switches"] == "override top_k=3"


def test_index_row_is_the_ingestion_of_the_run_time(db) -> None:
    from datetime import timedelta

    from sqlalchemy import select

    from app.models import IngestionRun

    first = db.execute(
        select(IngestionRun).where(IngestionRun.corpus_id == "live").order_by(IngestionRun.started_at).limit(1)
    ).scalar_one()
    before = repeat_runner.index_version(db, "live", first.started_at - timedelta(seconds=1))
    assert "chunking not recorded" in before  # nothing had been ingested yet then


def test_release_comes_from_env(monkeypatch) -> None:
    monkeypatch.setenv("BP_RELEASE", "2026.12-rc1")
    assert repeat_runner.app_release() == "2026.12-rc1"
    monkeypatch.delenv("BP_RELEASE")
    assert repeat_runner.app_release().startswith("bankpolicy-copilot ")


def test_limits(db, p01) -> None:
    with pytest.raises(ValueError):
        repeat_runner.start(db, p01, exercise_id="X", cases=[], request_id=_rid(), mode="rag", background=False)
    with pytest.raises(ValueError):
        repeat_runner.start(
            db, p01, exercise_id="X", cases=[RepeatCase("B01", B01)], runs_per_case=11,
            request_id=_rid(), mode="rag", background=False,
        )


def test_other_participant_cannot_read_the_job(db, p01) -> None:
    job_id = repeat_runner.start(
        db, p01, exercise_id="HO-6.5.3", cases=[RepeatCase("B01", B01)], runs_per_case=1,
        request_id=_rid(), mode="rag", background=False,
    )
    p02 = SessionUser.from_model(db.get(User, "USR-102"))
    assert repeat_runner.job(db, p02, job_id) is None
    trainer = SessionUser.from_model(db.get(User, "USR-003"))
    assert repeat_runner.job(db, trainer, job_id) is not None


def test_run_page_shows_the_pinned_block(db, p01, monkeypatch) -> None:
    monkeypatch.setenv("BP_MODE", "rag")
    get_settings.cache_clear()
    try:
        job_id = repeat_runner.start(
            db, p01, exercise_id="HO-6.5.3", cases=[RepeatCase("B01", B01)], runs_per_case=1,
            request_id=_rid(), mode="rag", background=False,
        )
        db.expire_all()
        run_id = repeat_runner.job(db, p01, job_id)["cases"][0]["runs"][0]["run_id"]
        client = TestClient(app)
        token = CSRF_PATTERN.search(client.get("/login").text).group(1)
        client.post("/login", data={"username": "p01", "password": SANDBOX_PASSWORD, "csrf_token": token})
        page = client.get(f"/assistant/runs/{run_id}")
        assert page.status_code == 200
        assert 'data-testid="pinned-config"' in page.text
        assert "Healthy baseline (none)" in page.text
        # The job id itself goes to the exercise page, not a broken run page.
        job_page = client.get(f"/assistant/runs/{job_id}", follow_redirects=False)
        assert job_page.status_code in (302, 303, 307)
        assert f"/lab/exercises/HO-6.5.3?job={job_id}" in job_page.headers["location"]
    finally:
        monkeypatch.setenv("BP_MODE", "conventional")
        get_settings.cache_clear()
