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


def test_requirements_json_is_current_and_traced() -> None:
    """Spec 9.2 and section 7: the committed export matches its sources, and every
    criterion traces to known business rules."""
    import json
    from pathlib import Path

    from app.requirements_export import build

    committed = json.loads(Path("aut/requirements.json").read_text(encoding="utf-8"))
    assert committed == json.loads(json.dumps(build())), "run: bp export-requirements"
    assert committed["criterion_ids"] == [f"AC-{n}" for n in range(1, 18)]
    assert committed["story_ids"] == [f"US-{n}" for n in range(1, 6)]
    assert len(committed["book_requirement_ids"]) == 48
    rules = {r["id"] for r in committed["modes"]["conventional"]["business_rules"]}
    assert rules == {f"BR-{n:02d}" for n in range(1, 14)}
