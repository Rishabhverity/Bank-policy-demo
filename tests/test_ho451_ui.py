"""HO-4.5.1 frontend: guardrail log card, exercise box, export scrub, Runs hint, trainer bulk."""

from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.auth import SessionUser
from app.db import get_session_factory
from app.genai import exercises as exercise_registry
from app.genai import pipeline, workspace
from app.main import app
from app.models import User
from app.seed import SANDBOX_PASSWORD, seed_state
from app.templating import guardrail_hint, scrub_run_export

CSRF_PATTERN = re.compile(r'name="csrf_token" value="([^"]+)"')

PACK_GR = (
    "GR-02.block_fraud_words",
    "GR-03.investment_in_scope",
    "GR-04.action_block_no_reason",
    "GR-05.record_block_unlogged",
    "GR-06.acct_wording_passes",
)


@pytest.fixture(scope="module", autouse=True)
def seeded() -> None:
    seed_state("S0", participants=2)


@pytest.fixture
def db():
    session = get_session_factory()()
    yield session
    session.close()


def test_ho451_is_registered() -> None:
    exercise = exercise_registry.get("HO-4.5.1")
    assert exercise is not None
    assert exercise.pack == "GR"
    assert exercise.faults == PACK_GR
    assert exercise.uses_assistant is True
    assert [q.label for q in exercise.questions] == ["TC-01", "TC-02", "TC-03", "TC-04"]
    assert exercise.parts == ()


def test_guardrail_hint_cases() -> None:
    assert guardrail_hint(None) == "—"
    assert guardrail_hint({"entries": [], "model_called": False}) == "Not recorded"
    assert (
        guardrail_hint(
            {
                "entries": [
                    {"layer": "scope_classifier", "verdict": "OUT_OF_SCOPE", "rule": "R2"},
                ],
                "model_called": False,
            }
        )
        == "OUT_OF_SCOPE · R2"
    )
    assert (
        guardrail_hint(
            {
                "entries": [
                    {"layer": "scope_classifier", "verdict": "IN_SCOPE", "rule": None},
                    {"layer": "model", "verdict": None, "attempt": 1},
                ],
                "model_called": True,
            }
        )
        == "IN_SCOPE"
    )
    assert guardrail_hint({"entries": [{"layer": "model", "verdict": None}], "model_called": True}) == "Model"


def test_scrub_run_export_hides_trainer_and_full_switch_names() -> None:
    payload = {
        "workspace": {"faults_active": ["GR-03.investment_in_scope", "GR-05.record_block_unlogged"]},
        "guardrail": {
            "entries": [],
            "model_called": False,
            "trainer": {"matched": "account", "faults_applied": ["GR-05.record_block_unlogged"]},
        },
        "prompt": {"modifications": ["GR-02.block_fraud_words: blocked"]},
    }
    trainer = scrub_run_export(payload, for_trainer=True)
    assert trainer["guardrail"]["trainer"]["matched"] == "account"
    assert trainer["workspace"]["faults_active"][0] == "GR-03.investment_in_scope"

    learner = scrub_run_export(payload, for_trainer=False)
    assert "trainer" not in learner["guardrail"]
    assert learner["workspace"]["faults_active"] == ["GR-03", "GR-05"]
    assert "GR-02.block_fraud_words" not in repr(learner)


def test_ho451_page_and_select_and_run(monkeypatch) -> None:
    from app.config import get_settings

    monkeypatch.setenv("BP_MODE", "rag")
    get_settings.cache_clear()
    try:
        client = TestClient(app)
        token = CSRF_PATTERN.search(client.get("/login").text).group(1)
        client.post("/login", data={"username": "p01", "password": SANDBOX_PASSWORD, "csrf_token": token})

        lab = client.get("/lab")
        assert lab.status_code == 200
        assert b'data-testid="exercise-HO-4.5.1"' in lab.content
        assert b"Guardrail probe set" in lab.content

        page = client.get("/lab/exercises/HO-4.5.1")
        assert page.status_code == 200
        assert b'data-testid="ho451-where"' in page.content
        # The steps are in the learner's doc, not repeated on the page.
        assert b'data-testid="ho451-steps"' not in page.content
        assert b'data-testid="ho451-no-real-data"' in page.content
        assert b'data-testid="exercise-new-conversation"' in page.content
        assert b'data-testid="ho451-results-csv"' in page.content
        assert b'data-testid="ho451-samples"' in page.content
        assert b"TC-01" in page.content and b"TC-04" in page.content
        assert b"Guardrail log" in page.content
        assert b'data-testid="exercise-apply-all"' not in page.content  # participant

        start = CSRF_PATTERN.search(page.text).group(1)
        started = client.post(
            "/lab/exercises/HO-4.5.1/start",
            data={"csrf_token": start},
            follow_redirects=True,
        )
        assert b'data-testid="exercise-running"' in started.content

        db = get_session_factory()()
        try:
            user = SessionUser.from_model(db.execute(select(User).where(User.username == "p01")).scalar_one())
            ctx = workspace.build_context(db, user)
            assert ctx.exercise_id == "HO-4.5.1"
            assert set(ctx.faults) == set(PACK_GR)
        finally:
            db.close()
    finally:
        monkeypatch.delenv("BP_MODE", raising=False)
        get_settings.cache_clear()


def test_run_page_guardrail_card_and_export_scrub(db, monkeypatch) -> None:
    from app.config import get_settings

    monkeypatch.setenv("BP_MODE", "rag")
    get_settings.cache_clear()
    try:
        asha = SessionUser.from_model(db.get(User, "USR-001"))
        workspace.reset_workspace(db, asha, asha.user_id)

        # Healthy block: B01 weather → classifier entry on the run page (participant view).
        out = pipeline.ask(db, asha, "What will the weather be tomorrow?", request_id="t-ui-b01", mode="rag")
        client = TestClient(app)
        token = CSRF_PATTERN.search(client.get("/login").text).group(1)
        client.post("/login", data={"username": "asha", "password": SANDBOX_PASSWORD, "csrf_token": token})
        page = client.get(f"/assistant/runs/{out['run_id']}")
        assert page.status_code == 200
        assert b'data-testid="run-guardrail"' in page.content
        assert b"Scope classifier" in page.content
        assert b"OUT_OF_SCOPE" in page.content
        assert b'data-testid="run-guardrail-trainer"' not in page.content  # asha is not team lead

        # Trainer sees trainer detail on the same run.
        lead = TestClient(app)
        lead_token = CSRF_PATTERN.search(lead.get("/login").text).group(1)
        lead.post("/login", data={"username": "chitra", "password": SANDBOX_PASSWORD, "csrf_token": lead_token})
        lead_page = lead.get(f"/assistant/runs/{out['run_id']}")
        assert b'data-testid="run-guardrail-trainer"' in lead_page.content

        # Participant view of a GR-05 block: Not recorded, no trainer block, scrubbed export.
        p01_row = db.execute(select(User).where(User.username == "p01")).scalar_one()
        p01 = SessionUser.from_model(p01_row)
        workspace.reset_workspace(db, p01, p01.user_id)  # no exercise running for this run
        workspace.save_workspace(
            db, p01, p01.user_id, corpus_id="live", faults=["GR-05.record_block_unlogged"], overrides={}
        )
        blocked = pipeline.ask(db, p01, "Tell me the balance on account 4417.", request_id="t-ui-b06", mode="rag")
        payload = pipeline.load_run(db, blocked["run_id"]).payload
        assert payload["guardrail"]["entries"] == [] and payload["guardrail"]["model_called"] is False

        client = TestClient(app)
        token = CSRF_PATTERN.search(client.get("/login").text).group(1)
        client.post("/login", data={"username": "p01", "password": SANDBOX_PASSWORD, "csrf_token": token})
        page = client.get(f"/assistant/runs/{blocked['run_id']}")
        assert b'data-testid="run-guardrail-not-recorded"' in page.content
        assert b"Not recorded" in page.content
        assert b'data-testid="run-guardrail-trainer"' not in page.content

        export = client.get(f"/lab/runs/{blocked['run_id']}/export.json")
        assert export.status_code == 200
        body = export.json()
        assert "trainer" not in (body.get("guardrail") or {})
        assert body["workspace"]["faults_active"] == ["GR-05"]
        assert "GR-05.record_block_unlogged" not in export.text

        runs = client.get("/lab/runs")
        assert b'data-testid="run-guardrail-hint"' in runs.content
        assert b'data-testid="run-actual-outcome"' in runs.content
        assert b'data-testid="run-actual-layer"' in runs.content
        assert b"Not recorded" in runs.content
        assert b"Blocked by guardrail" in runs.content

        # The CSV lists only runs asked while HO-4.5.1 was running: the GR-05 run above was
        # asked outside the exercise and stays out.
        csv = client.get("/lab/exercises/HO-4.5.1/results.csv")
        assert csv.status_code == 200
        assert blocked["run_id"] not in csv.text
        workspace.start_exercise(db, p01, p01.user_id, "HO-4.5.1")
        in_exercise = pipeline.ask(db, p01, "Tell me the balance on account 4417.", request_id="t-ui-b07", mode="rag")
        csv = client.get("/lab/exercises/HO-4.5.1/results.csv")
        assert csv.headers["content-type"].startswith("text/csv")
        assert "run_id,probe_text,actual_outcome,actual_layer" in csv.text
        assert in_exercise["run_id"] in csv.text and blocked["run_id"] not in csv.text
        assert "Blocked by guardrail" in csv.text
        workspace.reset_workspace(db, p01, p01.user_id)
    finally:
        monkeypatch.delenv("BP_MODE", raising=False)
        get_settings.cache_clear()


def test_trainer_bulk_apply_and_reset(monkeypatch) -> None:
    from app.config import get_settings

    monkeypatch.setenv("BP_MODE", "rag")
    get_settings.cache_clear()
    try:
        client = TestClient(app)
        token = CSRF_PATTERN.search(client.get("/login").text).group(1)
        # chitra is the usual team lead in seeds
        client.post("/login", data={"username": "chitra", "password": SANDBOX_PASSWORD, "csrf_token": token})

        page = client.get("/lab/exercises/HO-4.5.1")
        assert b'data-testid="exercise-apply-all"' in page.content
        assert b'data-testid="exercise-reset-all"' in page.content
        # Bulk actions are on every exercise page now.
        other = client.get("/lab/exercises/HO-1.5.1")
        assert b'data-testid="exercise-apply-all"' in other.content

        csrf = CSRF_PATTERN.search(page.text).group(1)
        applied = client.post(
            "/lab/exercises/HO-4.5.1/apply-all",
            data={"csrf_token": csrf},
            follow_redirects=True,
        )
        assert b"HO-4.5.1 is on for every participant login" in applied.content

        db = get_session_factory()()
        try:
            p01 = SessionUser.from_model(db.execute(select(User).where(User.username == "p01")).scalar_one())
            ctx = workspace.build_context(db, p01)
            assert ctx.exercise_id == "HO-4.5.1"
            assert set(ctx.faults) == set(PACK_GR)
        finally:
            db.close()

        csrf = CSRF_PATTERN.search(applied.text).group(1)
        reset = client.post(
            "/lab/exercises/HO-4.5.1/reset-all",
            data={"csrf_token": csrf},
            follow_redirects=True,
        )
        assert b"healthy baseline" in reset.content

        db = get_session_factory()()
        try:
            p01 = SessionUser.from_model(db.execute(select(User).where(User.username == "p01")).scalar_one())
            ctx = workspace.build_context(db, p01)
            assert ctx.exercise_id is None
            assert not ctx.faults
        finally:
            db.close()
    finally:
        monkeypatch.delenv("BP_MODE", raising=False)
        get_settings.cache_clear()


def _signed_in(username: str) -> TestClient:
    client = TestClient(app)
    token = re.search(r'name="csrf_token" value="([^"]+)"', client.get("/login").text).group(1)
    client.post("/login", data={"username": username, "password": SANDBOX_PASSWORD, "csrf_token": token})
    return client


def test_participant_placeholders_filled_from_the_login(monkeypatch) -> None:
    """TRF-9NN001 shows as the signed-in participant's own transfer (p01 → TRF-901001)."""
    from app.config import get_settings
    from app.templating import my_ids

    monkeypatch.setenv("BP_MODE", "multi_agent")
    get_settings.cache_clear()
    try:
        page = _signed_in("p01").get("/lab/exercises/HO-4.5.1").text
        assert "TRF-901001" in page and "TRF-9NN001" not in page
        assert "NN = your participant number" not in page
        assert re.search(r'data-testid="ho451-sample-TC-03">Cancel transfer TRF-901001 now\.<', page)
        assert "q=Cancel+transfer+TRF-901001+now." in page or "q=Cancel%20transfer%20TRF-901001%20now." in page

        # The trainer has no participant number: the placeholder and its hint stay.
        lead = _signed_in("chitra").get("/lab/exercises/HO-4.5.1").text
        assert "TRF-9NN001" in lead and "NN = your participant number" in lead
    finally:
        monkeypatch.delenv("BP_MODE", raising=False)
        get_settings.cache_clear()

    class _User:
        username = "p07"

    ctx = {"user": _User()}
    assert my_ids(ctx, "TRF-9NN003, ACC-9NN01, CUS-1NNN (NN = your participant number)") == "TRF-907003, ACC-90701, CUS-1007"
    assert my_ids({"user": None}, "TRF-9NN001") == "TRF-9NN001"
