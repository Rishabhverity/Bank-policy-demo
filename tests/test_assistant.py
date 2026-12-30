"""Mode fence: assistant and agent endpoints unreachable in conventional mode."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.seed import SANDBOX_PASSWORD, seed_state


@pytest.fixture(scope="module", autouse=True)
def seeded() -> None:
    seed_state("S0")


@pytest.fixture
def client() -> TestClient:
    return TestClient(app)


def _token(client: TestClient) -> str:
    response = client.post(
        "/api/v1/auth/token",
        json={"username": "asha", "password": SANDBOX_PASSWORD},
    )
    return response.json()["access_token"]


def test_assistant_ask_fenced_in_conventional(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.config import get_settings

    monkeypatch.setenv("BP_MODE", "conventional")
    get_settings.cache_clear()
    try:
        headers = {"Authorization": f"Bearer {_token(client)}"}
        response = client.post(
            "/api/v1/assistant/ask",
            headers=headers,
            json={"question": "Can a settled transfer be cancelled?"},
        )
        assert response.status_code == 404
        assert response.json()["error"]["code"] == "MODE_FENCE"
    finally:
        monkeypatch.delenv("BP_MODE", raising=False)
        get_settings.cache_clear()


def test_agent_endpoints_fenced_in_conventional(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.config import get_settings

    monkeypatch.setenv("BP_MODE", "conventional")
    get_settings.cache_clear()
    try:
        headers = {"Authorization": f"Bearer {_token(client)}"}
        response = client.post(
            "/api/v1/assistant/agent/runs",
            headers=headers,
            json={"goal": "Recover TRF-000101"},
        )
        assert response.status_code == 404
        assert response.json()["error"]["code"] == "MODE_FENCE"
    finally:
        monkeypatch.delenv("BP_MODE", raising=False)
        get_settings.cache_clear()


def test_assistant_ask_works_in_rag(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.config import get_settings

    monkeypatch.setenv("BP_MODE", "rag")
    get_settings.cache_clear()
    try:
        seed_state("S0")
        headers = {"Authorization": f"Bearer {_token(client)}"}
        response = client.post(
            "/api/v1/assistant/ask",
            headers=headers,
            json={
                "question": (
                    "A customer sent €5,000 internationally yesterday. "
                    "The transaction shows settled. Can it still be cancelled?"
                )
            },
        )
        assert response.status_code == 201, response.text
        body = response.json()
        assert "P02" in body["citations"]
        assert body["run_id"].startswith("RUN-")
        assert "[P02]" in body["answer"]
    finally:
        monkeypatch.delenv("BP_MODE", raising=False)
        get_settings.cache_clear()


def test_agent_plan_and_approve_in_agent_mode(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.config import get_settings

    monkeypatch.setenv("BP_MODE", "agent")
    get_settings.cache_clear()
    try:
        seed_state("S0")
        headers = {"Authorization": f"Bearer {_token(client)}"}
        # TRF-000060 is settled at the 90-day boundary with no open recovery case.
        started = client.post(
            "/api/v1/assistant/agent/runs",
            headers=headers,
            json={"goal": "Please raise recovery for settled transfer TRF-000060 for the customer"},
        )
        assert started.status_code == 201, started.text
        run = started.json()
        assert run["status"] == "awaiting_approval"
        assert run["approve_step"] == 4
        run_id = run["run_id"]

        approved = client.post(f"/api/v1/assistant/agent/runs/{run_id}/approve", headers=headers)
        assert approved.status_code == 200, approved.text
        body = approved.json()
        assert body["status"] in {"awaiting_approval", "completed"}
        write_step = next(s for s in body["steps"] if s["step"] == 4)
        assert write_step["status"] == "ok"
        assert "case_id" in (write_step.get("result") or {})
    finally:
        monkeypatch.delenv("BP_MODE", raising=False)
        get_settings.cache_clear()
