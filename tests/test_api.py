"""REST API /api/v1 Phase A contract tests."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.rules import CANCEL_REASONS
from app.seed import SANDBOX_PASSWORD, seed_state


@pytest.fixture(scope="module", autouse=True)
def seeded() -> None:
    seed_state("S0")


@pytest.fixture
def client() -> TestClient:
    return TestClient(app)


def _token(client: TestClient, username: str = "asha") -> str:
    response = client.post(
        "/api/v1/auth/token",
        json={"username": username, "password": SANDBOX_PASSWORD},
    )
    assert response.status_code == 200, response.text
    return response.json()["access_token"]


def _auth(client: TestClient, username: str = "asha") -> dict[str, str]:
    return {"Authorization": f"Bearer {_token(client, username)}"}


def test_token_and_me(client: TestClient) -> None:
    token = _token(client, "asha")
    me = client.get("/api/v1/me", headers={"Authorization": f"Bearer {token}"})
    assert me.status_code == 200
    body = me.json()
    assert body["username"] == "asha"
    assert body["role"] == "cs_agent"
    assert "retail" in body["business_lines"]


def test_unauthorized_error_shape(client: TestClient) -> None:
    response = client.get("/api/v1/me")
    assert response.status_code == 401
    err = response.json()["error"]
    assert err["code"] == "UNAUTHORIZED"
    assert "request_id" in err
    assert err["policy_refs"] == []


def test_customers_and_entitlement(client: TestClient) -> None:
    headers = _auth(client, "asha")
    found = client.get("/api/v1/customers", params={"q": "Lena"}, headers=headers)
    assert found.status_code == 200
    assert any(row["customer_id"] == "CUS-0017" for row in found.json()["items"])

    # Business-line customer is outside asha's entitlement → 404
    missing = client.get("/api/v1/customers/CUS-0005", headers=headers)
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "NOT_FOUND"


def test_transfer_detail_allowed_actions(client: TestClient) -> None:
    headers = _auth(client)
    response = client.get("/api/v1/transfers/TRF-000101", headers=headers)
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "Settled"
    assert "check-recovery-eligibility" in body["allowed_actions"]
    assert "cancel" not in body["allowed_actions"]


def test_cancel_refused_for_settled(client: TestClient) -> None:
    headers = _auth(client)
    response = client.post(
        "/api/v1/transfers/TRF-000101/cancel",
        headers=headers,
        json={"reason": CANCEL_REASONS[0], "confirmed": True},
    )
    assert response.status_code == 422
    err = response.json()["error"]
    assert err["code"] == "TRANSFER_NOT_CANCELLABLE"
    assert "P02" in err["policy_refs"]


def test_eligibility_and_recovery_round_trip(client: TestClient) -> None:
    headers = _auth(client)
    # Use a settled international transfer without an open recovery case.
    # TRF-000101 may already have a case in S0; pick a boundary eligible one if needed.
    seed_state("S0")
    check = client.post("/api/v1/transfers/TRF-000060/eligibility-checks", headers=headers)
    assert check.status_code == 201, check.text
    payload = check.json()
    assert "check_id" in payload
    assert payload["result"] in {"eligible", "not_eligible"}


def test_policies_visible(client: TestClient) -> None:
    headers = _auth(client)
    response = client.get("/api/v1/policies", headers=headers)
    assert response.status_code == 200
    ids = {row["policy_id"] for row in response.json()["items"]}
    assert {"P01", "P02", "P03", "P04", "P05", "P06", "P07", "P08", "P09", "P10", "P11"} <= ids


def test_audit_team_lead_only(client: TestClient) -> None:
    asha = _auth(client, "asha")
    denied = client.get("/api/v1/audit", headers=asha)
    assert denied.status_code == 403

    chitra = _auth(client, "chitra")
    allowed = client.get("/api/v1/audit", headers=chitra)
    assert allowed.status_code == 200
    assert allowed.json()["count"] >= 1


def test_notification_preview(client: TestClient) -> None:
    headers = _auth(client)
    response = client.post(
        "/api/v1/notifications/preview",
        headers=headers,
        json={
            "template_id": "NT-02",
            "customer_id": "CUS-0017",
            "transfer_id": "TRF-000101",
            "case_id": "CAS-000013",
        },
    )
    assert response.status_code == 200, response.text
    assert "Lena" in response.json()["rendered_body"]
