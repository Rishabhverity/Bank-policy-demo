"""Phase 2: tool guards, plan artifact, eligibility precondition, stop reasons."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.assistant import agent as agent_loop
from app.assistant.tools import (
    READ_TOOLS,
    WRITE_TOOLS,
    call_tool,
    raise_recovery_request,
    validate_tool_args,
)
from app.auth import SessionUser
from app.config import get_settings
from app.db import get_session_factory
from app.main import app
from app.models import User
from app.seed import SANDBOX_PASSWORD, seed_state
from app.services.errors import ServiceError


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


def test_tool_registry_covers_plan_tools() -> None:
    assert READ_TOOLS | WRITE_TOOLS == {
        "search_transactions",
        "get_policy",
        "check_recovery_eligibility",
        "raise_recovery_request",
        "send_notification",
    }


def test_validate_tool_args_schema() -> None:
    ok = validate_tool_args("get_policy", {"policy_id": "P03"})
    assert ok["policy_id"] == "P03"
    with pytest.raises(ServiceError) as exc:
        validate_tool_args("raise_recovery_request", {"transfer_id": "TRF-1", "check_id": ""})
    assert exc.value.code == "INVALID_TOOL_ARGS"


def test_raise_blocked_without_eligibility_check(db, asha: SessionUser) -> None:
    with pytest.raises(ServiceError) as exc:
        raise_recovery_request(
            db,
            asha,
            transfer_id="TRF-000060",
            check_id="",
            request_id="t-raise-block",
        )
    assert exc.value.code == "ELIGIBILITY_REQUIRED"


def test_get_policy_uses_rag(db, asha: SessionUser) -> None:
    result = call_tool(
        "get_policy",
        db,
        asha,
        {"policy_id": "P03", "request_id": "t-policy"},
    )
    assert result["policy_id"] == "P03"
    assert result.get("body") or result.get("answer")
    assert "retrieval" in result


def test_missing_transfer_is_not_defaulted(db, asha: SessionUser) -> None:
    result = agent_loop.start_agent_run(
        db,
        asha,
        "Please recover the settled transfer",
        request_id="t-agent-missing",
        mode="agent",
    )
    assert result["stop_reason"] == "missing_transfer"
    assert result["intent"] == "missing_transfer"
    blob = str(result["steps"]) + str(result["plan_artifact"])
    assert "TRF-000101" not in blob


def test_agent_plan_artifact_before_writes(db, asha: SessionUser) -> None:
    seed_state("S0")
    result = agent_loop.start_agent_run(
        db,
        asha,
        "Please raise recovery for settled transfer TRF-000060 for the customer",
        request_id="t-agent-plan",
        mode="agent",
    )
    assert result["plan_artifact"]["steps"]
    assert result["plan_artifact"]["available_tools"]
    assert result["status"] == "awaiting_approval"
    assert result["approve_step"] == 4
    assert result["stop_reason"] == "awaiting_approval"
    assert any(s["tool"] == "get_policy" and s["status"] == "ok" for s in result["steps"])
    assert any(
        s["tool"] == "check_recovery_eligibility" and s["status"] == "ok"
        for s in result["steps"]
    )


def test_agent_session_principal_isolated(db, asha: SessionUser) -> None:
    """Each run records the acting principal so sessions do not share identity."""
    from app.models import User

    chitra = SessionUser.from_model(db.get(User, "USR-003"))
    a = agent_loop.start_agent_run(
        db, asha, "Recover settled transfer TRF-000060", request_id="iso-a", mode="agent"
    )
    b = agent_loop.start_agent_run(
        db, chitra, "Recover settled transfer TRF-000060", request_id="iso-b", mode="agent"
    )
    assert a["run_id"] != b["run_id"]
    assert a["principal"] == asha.user_id
    assert b["principal"] == chitra.user_id
    assert a["plan_artifact"]["goal"]


def test_agent_stop_reason_recorded(db, asha: SessionUser) -> None:
    started = agent_loop.start_agent_run(
        db,
        asha,
        "Please raise recovery for settled transfer TRF-000060 for the customer",
        request_id="t-agent-stop",
        mode="agent",
    )
    from app.models import RunRecord

    run = db.get(RunRecord, started["run_id"])
    assert run is not None
    stopped = agent_loop.stop_run(db, run, reason="user_stop")
    assert stopped["status"] == "stopped"
    assert stopped["stop_reason"] == "user_stop"


def test_agent_api_approve_flow(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BP_MODE", "agent")
    get_settings.cache_clear()
    client = TestClient(app)
    try:
        seed_state("S0")
        token = client.post(
            "/api/v1/auth/token",
            json={"username": "asha", "password": SANDBOX_PASSWORD},
        ).json()["access_token"]
        headers = {"Authorization": f"Bearer {token}"}
        started = client.post(
            "/api/v1/assistant/agent/runs",
            headers=headers,
            json={"goal": "Please raise recovery for settled transfer TRF-000060 for the customer"},
        )
        assert started.status_code == 201, started.text
        run = started.json()
        assert run["plan_artifact"]
        run_id = run["run_id"]
        approved = client.post(
            f"/api/v1/assistant/agent/runs/{run_id}/approve", headers=headers
        )
        assert approved.status_code == 200, approved.text
        body = approved.json()
        write_step = next(s for s in body["steps"] if s["step"] == 4)
        assert write_step["status"] == "ok"
    finally:
        monkeypatch.delenv("BP_MODE", raising=False)
        get_settings.cache_clear()
