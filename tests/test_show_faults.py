"""BP_SHOW_FAULTS: with it off, participants see no fault switches, pack names or fault
codes anywhere (Seeded Defects Note O7: "If learners can see switch names, the defect
hunt is spoiled"); the trainer still sees everything. With it on (course build), the
pages are as before. The control run (faults off) is trainer only either way."""

from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.auth import SessionUser
from app.db import get_session_factory
from app.genai import pipeline, workspace
from app.main import app
from app.models import User
from app.seed import SANDBOX_PASSWORD, seed_state

CSRF_PATTERN = re.compile(r'name="csrf_token" value="([^"]+)"')
HO = "HO-1.5.1"
PAGE = f"/lab/exercises/{HO}"
CODES = ("TR-01", "TR-02")


@pytest.fixture(scope="module", autouse=True)
def seeded() -> None:
    seed_state("S0", participants=2)


@pytest.fixture
def rag(monkeypatch):
    from app.config import get_settings

    def _set(show: bool) -> None:
        monkeypatch.setenv("BP_MODE", "rag")
        monkeypatch.setenv("BP_SHOW_FAULTS", "true" if show else "false")
        get_settings.cache_clear()

    yield _set
    monkeypatch.delenv("BP_MODE", raising=False)
    monkeypatch.delenv("BP_SHOW_FAULTS", raising=False)
    get_settings.cache_clear()


def _login(username: str) -> TestClient:
    client = TestClient(app)
    token = CSRF_PATTERN.search(client.get("/login").text).group(1)
    client.post("/login", data={"username": username, "password": SANDBOX_PASSWORD, "csrf_token": token})
    return client


def _user(db, username: str) -> SessionUser:
    return SessionUser.from_model(db.execute(select(User).where(User.username == username)).scalar_one())


def _start(client: TestClient) -> None:
    token = CSRF_PATTERN.search(client.get(PAGE).text).group(1)
    client.post(f"{PAGE}/start", data={"csrf_token": token})


def _faults_of(username: str) -> list[str]:
    db = get_session_factory()()
    try:
        ws = workspace.get_workspace(db, _user(db, username).user_id)
        return sorted(ws.faults) if ws else []
    finally:
        db.close()


def _run_id(username: str) -> str:
    db = get_session_factory()()
    try:
        out = pipeline.ask(db, _user(db, username), "Can a settled international transfer be cancelled?", request_id="t-show-faults", mode="rag")
        db.commit()
        return out["run_id"]
    finally:
        db.close()


def _leaks(text: str) -> list[str]:
    return [c for c in CODES if c in text] + [w for w in ("pack TR", "fault switch", "faults active", "faults off") if w in text]


def test_hidden_participant_sees_no_fault_anywhere(rag) -> None:
    rag(False)
    client = _login("p01")
    _start(client)
    assert _faults_of("p01") == ["TR-01.drop_compliance_on_transfer", "TR-02.mismatched_retrieve_correlation"]

    for path in ("/assistant", "/lab", PAGE, "/lab/runs", "/lab/exercises"):
        page = client.get(path)
        assert page.status_code == 200, path
        assert _leaks(page.text) == [], (path, _leaks(page.text))
        assert 'data-testid="workspace-fault"' not in page.text

    lab = client.get("/lab").text
    assert 'name="faults"' not in lab
    assert 'data-testid="override-top_k"' in lab  # the overrides card stays
    assert 'data-testid="exercise-control"' not in client.get(PAGE).text

    run = client.get(f"/assistant/runs/{_run_id('p01')}")
    assert run.status_code == 200
    assert _leaks(run.text) == [], _leaks(run.text)
    assert 'data-testid="run-faults"' not in run.text
    assert "Changed from the healthy baseline" in run.text
    export = client.get(f"/lab/runs/{_run_id('p01')}/export.json")
    assert export.status_code == 200
    assert "faults_active" not in export.text and "TR-01" not in export.text


def test_hidden_participant_save_keeps_the_trainer_setup(rag) -> None:
    rag(False)
    client = _login("p01")
    _start(client)
    before = _faults_of("p01")
    token = CSRF_PATTERN.search(client.get("/lab").text).group(1)
    client.post("/lab/workspace", data={"csrf_token": token, "action": "save", "exercise": HO, "top_k": "3"})
    assert _faults_of("p01") == before and before
    db = get_session_factory()()
    try:
        assert workspace.get_workspace(db, _user(db, "p01").user_id).overrides.get("top_k") == 3
    finally:
        db.close()


def test_parts_control_button_is_trainer_only(rag) -> None:
    rag(True)
    lead = _login("chitra")
    _start(lead)
    # HO-3.5.1 parts only show seeds (whole pack): no control in the parts box for anyone;
    # the trainer's control run stays in the page header.
    assert 'data-testid="parts-control"' not in _login("p01").get("/lab/exercises/HO-3.5.1").text
    assert 'data-testid="parts-control"' not in lead.get("/lab/exercises/HO-3.5.1").text
    assert 'data-testid="exercise-control"' in lead.get(PAGE).text


def test_control_run_is_trainer_only(rag) -> None:
    rag(True)
    client = _login("p01")
    _start(client)
    assert 'data-testid="exercise-control"' not in client.get(PAGE).text
    token = CSRF_PATTERN.search(client.get(PAGE).text).group(1)
    client.post(f"{PAGE}/control", data={"csrf_token": token})
    assert _faults_of("p01")  # still on


def test_trainer_sees_faults_when_hidden(rag) -> None:
    rag(False)
    lead = _login("chitra")
    _start(lead)
    assert 'data-testid="workspace-fault"' in lead.get("/assistant").text
    assert 'data-testid="exercise-control"' in lead.get(PAGE).text
    assert 'name="faults"' in lead.get("/lab").text


def test_shown_while_building(rag) -> None:
    rag(True)
    client = _login("p01")
    _start(client)
    text = client.get("/assistant").text
    assert 'data-testid="workspace-fault"' in text and "TR-01" in text
    assert 'name="faults"' in client.get("/lab").text
