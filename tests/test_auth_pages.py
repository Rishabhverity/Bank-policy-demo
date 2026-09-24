"""Sign-in, session, and shell behaviour."""

from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.seed import SANDBOX_PASSWORD, seed_state

CSRF_PATTERN = re.compile(r'name="csrf_token" value="([^"]+)"')


@pytest.fixture(scope="module", autouse=True)
def seeded() -> None:
    seed_state("S0")


@pytest.fixture
def client() -> TestClient:
    return TestClient(app, follow_redirects=False)


def _csrf(html: str) -> str:
    match = CSRF_PATTERN.search(html)
    assert match, "no csrf token in page"
    return match.group(1)


def sign_in(client: TestClient, username: str, password: str = SANDBOX_PASSWORD):
    page = client.get("/login")
    return client.post(
        "/login",
        data={"username": username, "password": password, "csrf_token": _csrf(page.text)},
    )


def test_health_endpoints_still_work(client: TestClient) -> None:
    assert client.get("/healthz").json() == {"status": "ok"}
    assert client.get("/version").status_code == 200


def test_root_redirects_to_login_when_signed_out(client: TestClient) -> None:
    response = client.get("/")
    assert response.status_code == 302
    assert response.headers["location"] == "/login"


def test_login_page_has_testids(client: TestClient) -> None:
    html = client.get("/login").text
    for testid in ("login-username", "login-password", "login-submit"):
        assert f'data-testid="{testid}"' in html


def test_bad_password_shows_error(client: TestClient) -> None:
    response = sign_in(client, "asha", "wrong-pass")
    assert response.status_code == 200
    assert 'data-testid="login-error"' in response.text
    assert "Username or password is incorrect." in response.text


def test_login_requires_csrf(client: TestClient) -> None:
    client.get("/login")
    response = client.post("/login", data={"username": "asha", "password": SANDBOX_PASSWORD})
    assert response.status_code == 400
    assert 'data-testid="login-error"' in response.text


def test_successful_login_redirects_to_dashboard(client: TestClient) -> None:
    response = sign_in(client, "asha")
    assert response.status_code == 303
    assert response.headers["location"] == "/dashboard"

    dashboard = client.get("/dashboard")
    assert dashboard.status_code == 200
    assert "Good morning, Asha" in dashboard.text
    assert "cs_agent · Retail · IN, EU" in dashboard.text
    assert "AR" in dashboard.text

    root = client.get("/")
    assert root.headers["location"] == "/dashboard"


def test_dashboard_requires_authentication(client: TestClient) -> None:
    response = client.get("/dashboard")
    assert response.status_code == 302
    assert response.headers["location"] == "/login"


def test_audit_link_only_for_team_lead(client: TestClient) -> None:
    sign_in(client, "asha")
    assert 'data-testid="nav-audit"' not in client.get("/dashboard").text
    assert client.get("/audit").status_code == 302

    lead = TestClient(app, follow_redirects=False)
    sign_in(lead, "chitra")
    lead_dashboard = lead.get("/dashboard")
    assert 'data-testid="nav-audit"' in lead_dashboard.text
    assert "team_lead · All lines · IN, EU" in lead_dashboard.text
    assert lead.get("/audit").status_code == 200


def test_sign_out_clears_session(client: TestClient) -> None:
    sign_in(client, "ben")
    token = _csrf(client.get("/dashboard").text)

    response = client.post("/logout", data={"csrf_token": token})
    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    assert client.get("/dashboard").headers["location"] == "/login"


def test_idle_session_expires(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    from datetime import timedelta

    from app import auth, clock

    sign_in(client, "asha")
    assert client.get("/dashboard").status_code == 200

    real_now = clock.now()
    monkeypatch.setattr(auth.clock, "now", lambda: real_now + timedelta(minutes=31))
    assert client.get("/dashboard").headers["location"] == "/login"
