"""Phase 3: live multi-agent hand-offs, remit, bounded stop."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.assistant.multi_agent import (
    _validate_handoff,
    multi_run_for,
    run_multi_agent,
)
from app.auth import SessionUser
from app.config import get_settings
from app.db import get_session_factory
from app.main import app
from app.models import RunRecord, User
from app.seed import SANDBOX_PASSWORD, seed_state


@pytest.fixture(scope="module", autouse=True)
def seeded() -> None:
    seed_state("S0")


@pytest.fixture
def db():
    session = get_session_factory()()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture
def asha(db) -> SessionUser:
    row = db.get(User, "USR-001")
    assert row is not None
    return SessionUser.from_model(row)


def test_invalid_handoff_rejected() -> None:
    errs = _validate_handoff("retrieval", "recovery", {"chunk_ids": ["x"]})
    assert any(e.startswith("INVALID_EDGE") for e in errs)


def test_drafting_requires_evidence() -> None:
    errs = _validate_handoff("retrieval", "drafting", {})
    assert "MISSING_EVIDENCE" in errs


def test_recovery_requires_compliance_pass() -> None:
    errs = _validate_handoff(
        "compliance",
        "recovery",
        {"draft_answer": "x", "compliance_pass": False},
    )
    assert "COMPLIANCE_NOT_PASSED" in errs


def test_live_multi_agent_run(db, asha: SessionUser) -> None:
    seed_state("S0")
    view = run_multi_agent(
        db,
        asha,
        (
            "Customer asks whether the €5,000 settled transfer TRF-000101 can still be "
            "cancelled, and whether recovery is available."
        ),
        request_id="t-multi-live",
        run_id="MAR-000401",
    )
    assert view.run_id == "MAR-000401"
    roles = [s.role for s in view.specialists]
    assert roles == ["retrieval", "drafting", "compliance", "recovery"]
    assert view.specialists[0].handoff == "handed to drafting"
    assert "handed to compliance" in view.specialists[1].handoff
    record = db.get(RunRecord, "MAR-000401")
    assert record is not None
    assert record.mode == "multi_agent"
    payload = record.payload or {}
    assert payload.get("delegations")
    assert payload.get("roster")
    assert payload.get("stop_reason")


def test_multi_page_and_api(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BP_MODE", "multi_agent")
    get_settings.cache_clear()
    try:
        seed_state("S0")
        client = TestClient(app)
        # Sign-in for UI
        import re

        page = client.get("/login")
        token = re.search(r'name="csrf_token" value="([^"]+)"', page.text).group(1)
        client.post(
            "/login",
            data={"username": "asha", "password": SANDBOX_PASSWORD, "csrf_token": token},
        )
        multi = client.get("/assistant/multi/MAR-000401")
        assert multi.status_code == 200
        assert 'data-testid="multi-specialists"' in multi.text
        assert "handed to drafting" in multi.text

        api_token = client.post(
            "/api/v1/auth/token",
            json={"username": "asha", "password": SANDBOX_PASSWORD},
        ).json()["access_token"]
        started = client.post(
            "/api/v1/assistant/multi/runs",
            headers={"Authorization": f"Bearer {api_token}"},
            json={"goal": "Can TRF-000101 be recovered?"},
        )
        assert started.status_code == 201, started.text
        body = started.json()
        assert body["specialists"]
        assert body["run_id"].startswith("MAR-")
    finally:
        monkeypatch.delenv("BP_MODE", raising=False)
        get_settings.cache_clear()


def test_missing_transfer_does_not_default(db, asha: SessionUser) -> None:
    seed_state("S0")
    view = run_multi_agent(
        db,
        asha,
        "Can this payment be recovered?",
        request_id="t-multi-missing",
        run_id="MAR-000778",
    )
    record = db.get(RunRecord, "MAR-000778")
    assert record is not None
    assert record.payload.get("stop_reason") == "missing_transfer"
    assert record.payload.get("transfer_id") == ""
    assert "TRF-000101" not in (view.goal or "")


def test_existing_multi_run_is_not_rerun(db, asha: SessionUser) -> None:
    seed_state("S0")
    run_multi_agent(
        db,
        asha,
        "What does approved policy say about domestic scheduled payments?",
        request_id="t-multi-keep",
        run_id="MAR-000777",
    )
    again = multi_run_for("MAR-000777", db=db, user=asha, request_id="t-multi-keep-2")
    assert again is not None
    assert again.goal.startswith("What does approved policy")
    record = db.get(RunRecord, "MAR-000777")
    assert record is not None
    assert record.request_id == "t-multi-keep"


def test_multi_run_for_loads_live(db, asha: SessionUser) -> None:
    view = multi_run_for("MAR-000401", db=db, user=asha, request_id="t-multi-for")
    assert view is not None
    assert view.specialists[0].role == "retrieval"


def test_policy_only_skips_recovery(db, asha: SessionUser) -> None:
    seed_state("S0")
    view = run_multi_agent(
        db,
        asha,
        "What does approved policy say about domestic scheduled payments?",
        request_id="t-multi-policy",
        run_id="MAR-POLICY",
    )
    by_role = {s.role: s for s in view.specialists}
    assert by_role["retrieval"].status == "done"
    assert by_role["drafting"].status == "done"
    assert by_role["compliance"].status in {"done", "blocked"}
    if by_role["compliance"].status == "done":
        assert by_role["recovery"].status == "skipped"
    record = db.get(RunRecord, "MAR-POLICY")
    assert record is not None
    assert record.payload.get("write_performed") is False
