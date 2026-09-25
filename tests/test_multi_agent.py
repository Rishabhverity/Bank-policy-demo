"""Multi-agent mode fence and seeded supervisor page."""

from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import app
from app.seed import SANDBOX_PASSWORD, seed_state

CSRF_PATTERN = re.compile(r'name="csrf_token" value="([^"]+)"')


@pytest.fixture(scope="module", autouse=True)
def seeded() -> None:
    seed_state("S0")


def sign_in(username: str = "asha") -> TestClient:
    client = TestClient(app, follow_redirects=False)
    page = client.get("/login")
    token = CSRF_PATTERN.search(page.text).group(1)
    client.post(
        "/login",
        data={"username": username, "password": SANDBOX_PASSWORD, "csrf_token": token},
    )
    return client


@pytest.fixture(autouse=True)
def _clear_mode():
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_multi_agent_fenced_outside_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BP_MODE", "agent")
    get_settings.cache_clear()
    client = sign_in()
    page = client.get("/assistant/multi/MAR-000401")
    assert page.status_code == 403
    assert "Multi-agent runs not available" in page.text


def test_multi_agent_page_in_multi_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BP_MODE", "multi_agent")
    get_settings.cache_clear()
    client = sign_in()
    page = client.get("/assistant/multi/MAR-000401")
    assert page.status_code == 200
    html = page.text
    assert 'data-testid="multi-specialists"' in html
    for role in ("retrieval", "drafting", "compliance", "recovery"):
        assert f'data-testid="specialist-{role}"' in html
    assert "handed to drafting" in html
    assert "Supervisor" in html


def test_multi_agent_api_fence(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BP_MODE", "conventional")
    get_settings.cache_clear()
    client = TestClient(app)
    token = client.post(
        "/api/v1/auth/token",
        json={"username": "asha", "password": SANDBOX_PASSWORD},
    ).json()["access_token"]
    response = client.get(
        "/api/v1/assistant/multi/runs/MAR-000401",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "MODE_FENCE"
