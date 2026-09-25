"""OpenAPI document exposes /api/v1 paths."""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.main import app


def test_openapi_json_lists_v1_paths() -> None:
    client = TestClient(app)
    response = client.get("/api/openapi.json")
    assert response.status_code == 200
    body = response.json()
    paths = body.get("paths") or {}
    assert "/api/v1/auth/token" in paths
    assert "/api/v1/me" in paths
    assert "/api/v1/transfers/{transfer_id}" in paths
    assert body.get("info", {}).get("title") == "BankPolicy Copilot"


def test_swagger_ui_available() -> None:
    client = TestClient(app)
    response = client.get("/api/docs")
    assert response.status_code == 200
    assert "swagger" in response.text.lower() or "openapi" in response.text.lower()
