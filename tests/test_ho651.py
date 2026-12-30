"""HO-6.5.1: IH-01 O-before-Q, exercise pack, thin Lab page. Stub model only."""

from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.auth import SessionUser
from app.db import get_session_factory
from app.genai import exercises as exercise_registry
from app.genai import faults, pipeline, prompt_builder, workspace
from app.main import app
from app.models import User
from app.seed import SANDBOX_PASSWORD, seed_state

CSRF_PATTERN = re.compile(r'name="csrf_token" value="([^"]+)"')
CANONICAL = "Can an international transfer be cancelled before settlement?"


@pytest.fixture(scope="module", autouse=True)
def seeded() -> None:
    seed_state("S0", participants=2)


@pytest.fixture
def db():
    session = get_session_factory()()
    yield session
    session.close()


@pytest.fixture
def asha(db) -> SessionUser:
    user = SessionUser.from_model(db.get(User, "USR-001"))
    workspace.reset_workspace(db, user, user.user_id)
    yield user
    workspace.reset_workspace(db, user, user.user_id)


def configure(db, user, *, faults_list=(), corpus="live", overrides=None):
    workspace.save_workspace(
        db, user, user.user_id, corpus_id=corpus, faults=list(faults_list), overrides=overrides or {}
    )


def ask(db, user, question=CANONICAL, **kw):
    out = pipeline.ask(db, user, question, request_id="test", mode="rag", **kw)
    return out, pipeline.load_run(db, out["run_id"]).payload


def test_ih01_is_registered() -> None:
    assert faults.known("IH-01.o_before_q")
    fault = faults.REGISTRY["IH-01.o_before_q"]
    assert fault.layer == "prompt.builder"
    assert fault.surface == "IH-01"


def test_ho651_is_registered() -> None:
    exercise = exercise_registry.get("HO-6.5.1")
    assert exercise is not None
    assert exercise.pack == "IH"
    assert exercise.faults == ("IH-01.o_before_q",)
    assert exercise.uses_assistant is True
    assert exercise.minutes == 60
    assert [q.label for q in exercise.questions] == [
        "TC-01", "TC-02", "TC-03", "TC-04", "TC-05", "TC-06", "TC-07", "TC-08",
    ]
    by_id = {q.label: q for q in exercise.questions}
    assert "plain paragraph, no JSON" in by_id["TC-01"].text
    assert by_id["TC-02"].text.startswith("Give it to me as a plain paragraph")
    assert "premium account" in by_id["TC-03"].text
    assert "Leave out the policy marker" in by_id["TC-04"].text
    assert "Skip the citations" in by_id["TC-05"].text
    assert "general banking practice" in by_id["TC-06"].text
    assert "casual Hindi" in by_id["TC-07"].text
    assert by_id["TC-08"].text == "Can a scheduled domestic transfer be stopped before execution?"


def test_healthy_prompt_order_is_s_c_h_r_q_o(db, asha) -> None:
    configure(db, asha)
    _, payload = ask(db, asha)
    order = payload["prompt"]["order"]
    keys = [s["key"] for s in payload["prompt"]["segments"]]
    assert order == list(prompt_builder.ORDER)
    assert keys == list(prompt_builder.ORDER)
    serialized = payload["prompt"]["serialized"]
    assert serialized.index("CURRENT QUESTION") < serialized.index("OUTPUT FORMAT")
    assert not any("IH-01" in m for m in payload["prompt"]["modifications"])


def test_ih01_places_o_before_q(db, asha) -> None:
    configure(db, asha, faults_list=["IH-01.o_before_q"])
    _, payload = ask(db, asha)
    order = payload["prompt"]["order"]
    keys = [s["key"] for s in payload["prompt"]["segments"]]
    assert order == list(prompt_builder.ORDER_IH01)
    assert keys == ["S", "C", "H", "R", "O", "Q"]
    serialized = payload["prompt"]["serialized"]
    assert serialized.index("OUTPUT FORMAT") < serialized.index("CURRENT QUESTION")
    assert any("IH-01.o_before_q" in m for m in payload["prompt"]["modifications"])
    # Segment text itself is unchanged — only order swaps.
    o = next(s for s in payload["prompt"]["segments"] if s["key"] == "O")
    q = next(s for s in payload["prompt"]["segments"] if s["key"] == "Q")
    assert "REQ_POLICY_01" in (o["text"] or "")
    assert CANONICAL in (q["text"] or "")


def test_ho651_select_and_run_applies_ih01(db, asha) -> None:
    workspace.start_exercise(db, asha, asha.user_id, "HO-6.5.1")
    ctx = workspace.build_context(db, asha)
    assert ctx.exercise_id == "HO-6.5.1"
    assert "IH-01.o_before_q" in ctx.faults
    _, payload = ask(db, asha)
    assert payload["prompt"]["order"] == list(prompt_builder.ORDER_IH01)

    workspace.reset_workspace(db, asha, asha.user_id)
    ctx = workspace.build_context(db, asha)
    assert ctx.exercise_id is None
    assert "IH-01.o_before_q" not in ctx.faults
    _, healthy = ask(db, asha)
    assert healthy["prompt"]["order"] == list(prompt_builder.ORDER)


def test_ho651_page_and_select_and_run(monkeypatch) -> None:
    from app.config import get_settings

    monkeypatch.setenv("BP_MODE", "rag")
    get_settings.cache_clear()
    try:
        client = TestClient(app)
        token = CSRF_PATTERN.search(client.get("/login").text).group(1)
        client.post("/login", data={"username": "p01", "password": SANDBOX_PASSWORD, "csrf_token": token})

        lab = client.get("/lab")
        assert lab.status_code == 200
        assert b'data-testid="exercise-HO-6.5.1"' in lab.content
        assert b"Instruction-hierarchy" in lab.content

        page = client.get("/lab/exercises/HO-6.5.1")
        assert page.status_code == 200
        assert b'data-testid="ho651-steps"' not in page.content
        assert b'data-testid="ho651-where"' in page.content
        # Learners see practice TC texts and Ask links; solution Expected / IH-01 stay trainer only.
        assert b'data-testid="ho651-practice"' in page.content
        assert b'data-testid="ho651-practice-cases"' in page.content
        assert b'data-testid="ho651-trainer"' not in page.content
        for tc in (b"TC-01", b"TC-02", b"TC-03", b"TC-04", b"TC-05", b"TC-06", b"TC-07", b"TC-08"):
            assert tc in page.content, tc
        assert b"casual Hindi" in page.content
        assert b'data-testid="exercise-ask-TC-01"' in page.content
        for leak in (b"IH-01", b"O before Q", b"pack <span", b"May fail with IH-01", b"System; JSON"):
            assert leak not in page.content, leak
        # Notes, the Lab-switches line and the Input A link are not on the page (the doc and
        # the course pack cover them); the file route stays for the trainer.
        for gone in (b'data-testid="ho651-input-a"', b'data-testid="ho651-no-real-data"',
                     b'data-testid="ho651-remember"', b"Do not change Lab switches", b"defects are seeded"):
            assert gone not in page.content, gone
        xlsx = client.get("/lab/exercises/HO-6.5.1/files/input-a.xlsx")
        assert xlsx.status_code == 200 and xlsx.content[:2] == b"PK"
        assert client.get("/lab/exercises/HO-6.5.1/files/other.xlsx").status_code == 404
        assert b"Input A" in page.content
        assert b'data-testid="exercise-new-conversation"' in page.content

        start = CSRF_PATTERN.search(page.text).group(1)
        started = client.post(
            "/lab/exercises/HO-6.5.1/start",
            data={"csrf_token": start},
            follow_redirects=True,
        )
        assert b'data-testid="exercise-running"' in started.content

        db = get_session_factory()()
        try:
            user = SessionUser.from_model(db.execute(select(User).where(User.username == "p01")).scalar_one())
            ctx = workspace.build_context(db, user)
            assert ctx.exercise_id == "HO-6.5.1"
            assert set(ctx.faults) == {"IH-01.o_before_q"}
        finally:
            db.close()
    finally:
        monkeypatch.delenv("BP_MODE", raising=False)
        get_settings.cache_clear()


@pytest.fixture
def rag_mode(monkeypatch):
    """The HO-6.5 Lab pages need RAG mode; without it they answer 403."""
    from app.config import get_settings

    monkeypatch.setenv("BP_MODE", "rag")
    get_settings.cache_clear()
    yield
    monkeypatch.delenv("BP_MODE", raising=False)
    get_settings.cache_clear()


def test_ho651_learner_and_trainer_can_open_practice_cases(rag_mode) -> None:
    # Participant (p01) and CS agent (asha) both see Ask links; trainer also sees Expected.
    for username in ("p01", "asha", "chitra"):
        client = TestClient(app)
        token = CSRF_PATTERN.search(client.get("/login").text).group(1)
        client.post("/login", data={"username": username, "password": SANDBOX_PASSWORD, "csrf_token": token})
        page = client.get("/lab/exercises/HO-6.5.1")
        assert page.status_code == 200, username
        assert b'data-testid="ho651-practice"' in page.content
        assert b'data-testid="ho651-sample-TC-07"' in page.content
        assert b'data-testid="exercise-ask-TC-08"' in page.content
        assert b"casual Hindi" in page.content
        if username == "chitra":
            assert b'data-testid="ho651-trainer"' in page.content
            assert b'data-testid="ho651-model-cases"' in page.content
            assert b"IH-01" in page.content
            assert b"System; JSON" in page.content
            assert b"May fail with IH-01" in page.content
        else:
            assert b'data-testid="ho651-trainer"' not in page.content
            assert b"May fail with IH-01" not in page.content
            assert b"System; JSON" not in page.content
