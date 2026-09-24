"""Screens 02 to 06: dashboard, customer search and profile, transfers and detail."""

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


def sign_in(username: str) -> TestClient:
    client = TestClient(app, follow_redirects=False)
    page = client.get("/login")
    token = CSRF_PATTERN.search(page.text).group(1)
    client.post(
        "/login",
        data={"username": username, "password": SANDBOX_PASSWORD, "csrf_token": token},
    )
    return client


@pytest.fixture
def asha() -> TestClient:
    return sign_in("asha")


@pytest.fixture
def ben() -> TestClient:
    return sign_in("ben")


def _ids(html: str, prefix: str) -> list[str]:
    """Record ids in the order the page lists them, without repeats."""
    seen: list[str] = []
    for match in re.finditer(rf"{prefix}-\d+", html):
        if match.group(0) not in seen:
            seen.append(match.group(0))
    return seen


# --------------------------------------------------------------- 02 dashboard


def test_dashboard_counters_match_the_seeded_cases(asha: TestClient) -> None:
    html = asha.get("/dashboard").text

    assert '<p class="stat-value" data-testid="counter-my-open-cases">4</p>' in html
    assert '<p class="stat-value" data-testid="counter-awaiting-approval">1</p>' in html
    assert 'data-testid="counter-fraud-open">2</p>' in html
    assert "Visible to team leads for action" in html


def test_dashboard_lists_my_open_cases_newest_first(asha: TestClient) -> None:
    html = asha.get("/dashboard").text
    table = html.split('data-testid="my-open-cases"')[1].split("</section>")[0]

    assert _ids(table, "CAS") == ["CAS-000012", "CAS-000011", "CAS-000009", "CAS-000006"]
    assert _ids(table, "TRF") == ["TRF-000233", "TRF-000187", "TRF-000164", "TRF-000121"]
    for status in ("In progress", "Under review", "Awaiting approval", "Open"):
        assert f">{status}</span>" in table
    assert 'class="badge badge--high"' in table


def test_dashboard_recently_viewed_follows_the_session(asha: TestClient) -> None:
    asha.get("/transfers/TRF-000054")
    asha.get("/transfers/TRF-000101")

    html = asha.get("/dashboard").text
    card = html.split('data-testid="recently-viewed-transfers"')[1].split("</section>")[0]
    assert _ids(card, "TRF") == ["TRF-000101", "TRF-000054"]
    assert "€5,000.00" in card
    assert "£760.00" in card


# ---------------------------------------------------------- 03 customer search


def test_customer_search_finds_lena_with_le_h(asha: TestClient) -> None:
    html = asha.get("/customers?q=le+h").text

    assert _ids(html, "CUS") == [
        "CUS-0017",
        "CUS-0023",
        "CUS-0031",
        "CUS-0008",
        "CUS-0036",
    ]
    assert "Lena Hoffmann" in html
    assert "5 results · at most 50 per page" in html


def test_customer_search_shows_the_entitlement_notice(asha: TestClient) -> None:
    html = asha.get("/customers").text
    assert (
        "Results are limited to your entitlement: Retail business line, India and EU. "
        "Customers outside it are not shown." in html
    )


def test_kyc_badges_carry_their_own_class(asha: TestClient) -> None:
    html = asha.get("/customers?q=le+h").text
    assert 'class="badge badge--verified"' in html
    assert 'class="badge badge--pending"' in html
    assert 'class="badge badge--expired"' in html


def test_search_by_customer_id_and_account_number(asha: TestClient) -> None:
    assert "Lena Hoffmann" in asha.get("/customers?q=CUS-0017").text
    assert "Lena Hoffmann" in asha.get("/customers?q=ACC-00031").text
    assert "Lena Hoffmann" in asha.get("/customers?q=XB42+1000+0000+0031+77").text


def test_searching_a_transfer_id_goes_to_the_transfer(asha: TestClient) -> None:
    response = asha.get("/customers?q=TRF-000101")
    assert response.status_code == 302
    assert response.headers["location"] == "/transfers/TRF-000101"


# ------------------------------------------------------------- entitlement scope


def test_asha_cannot_see_a_business_line_customer(asha: TestClient) -> None:
    results = asha.get("/customers?q=Hanseatic").text.split('data-testid="customer-results"')[1]
    assert "Hanseatic" not in results
    assert "No customers match that search." in results
    assert asha.get("/customers/CUS-0005").status_code == 404


def test_ben_can_see_his_business_line_customer(ben: TestClient) -> None:
    assert "Hanseatic Freight GmbH" in ben.get("/customers?q=Hanseatic").text

    profile = ben.get("/customers/CUS-0005")
    assert profile.status_code == 200
    assert "Hanseatic Freight GmbH" in profile.text


def test_ben_cannot_see_a_retail_customer_or_transfer(ben: TestClient) -> None:
    assert ben.get("/customers/CUS-0017").status_code == 404
    assert ben.get("/transfers/TRF-000101").status_code == 404


def test_asha_cannot_see_a_business_line_transfer(asha: TestClient) -> None:
    assert asha.get("/transfers/TRF-000063").status_code == 404
    assert "TRF-000063" not in asha.get("/transfers").text


# --------------------------------------------------------- 04 customer profile


def test_customer_profile_shows_details_accounts_and_transfers(asha: TestClient) -> None:
    html = asha.get("/customers/CUS-0017").text

    assert "Lena Hoffmann" in html
    assert "customer since 14 Mar 2021" in html
    assert "Germany" in html
    assert "ACC-00031" in html
    assert "XB42 1000 0000 0031 77" in html
    assert "€18,420.55" in html
    assert "£2,106.00" in html

    transfers = html.split('data-testid="customer-transfers"')[1]
    assert _ids(transfers, "TRF") == [
        "TRF-000101",
        "TRF-000118",
        "TRF-000097",
        "TRF-000090",
        "TRF-000081",
    ]
    for status in ("Settled", "Pending", "Executed", "Returned", "Cancelled"):
        assert f">{status}</span>" in transfers
    assert "Atelier Moreau SARL · FR" in transfers
    assert "Domestic instant" in transfers


# ------------------------------------------------------------- 05 transfers list


def test_transfer_list_shows_the_newest_rows_with_badges(asha: TestClient) -> None:
    html = asha.get("/transfers").text

    listed = _ids(html.split('data-testid="transfer-results"')[1], "TRF")
    assert listed[:4] == ["TRF-000101", "TRF-000118", "TRF-000072", "TRF-000233"]
    assert "Lena Hoffmann" in html
    assert "₹48,000.00" in html
    assert 'data-testid="fraud-flag-badge"' in html
    assert "at most 50 per page" in html


def test_transfer_list_filters(asha: TestClient) -> None:
    pending = asha.get("/transfers?status=Pending&type=&date_from=&date_to=&reference=").text
    rows = pending.split('data-testid="transfer-results"')[1]
    assert "TRF-000118" in rows
    assert "TRF-000101" not in rows

    by_reference = asha.get("/transfers?reference=INV-2026-0931").text
    rows = by_reference.split('data-testid="transfer-results"')[1]
    assert _ids(rows, "TRF") == ["TRF-000101"]

    by_type = asha.get("/transfers?type=domestic_instant").text
    rows = by_type.split('data-testid="transfer-results"')[1]
    assert "TRF-000097" in rows
    assert "TRF-000101" not in rows

    windowed = asha.get("/transfers?date_from=01+Sep+2026&date_to=01+Oct+2026").text
    rows = windowed.split('data-testid="transfer-results"')[1]
    assert "TRF-000101" in rows
    assert "TRF-000044" not in rows


def test_transfer_list_caps_at_fifty_rows(asha: TestClient) -> None:
    html = asha.get("/transfers").text
    rows = html.split('data-testid="transfer-results"')[1]
    assert rows.count('<tr>\n        <td><a class="mono"') <= 50
    assert "50 results · at most 50 per page" in html


# ------------------------------------------------------------ 06 transfer detail


def test_settled_transfer_shows_badge_and_cancellation_message(asha: TestClient) -> None:
    html = asha.get("/transfers/TRF-000101").text

    assert '<span class="badge badge--settled" data-testid="transfer-status-badge">Settled</span>' in html
    assert 'data-testid="cancellation-unavailable-message"' in html
    assert "Standard cancellation is not available after settlement." in html
    assert "This transfer settled on 30 Sep 2026." in html
    assert 'href="/policies/P02">P02 Settlement Policy</a>' in html
    assert "A recovery request may be possible under P03." in html

    assert 'data-testid="action-check-recovery-eligibility"' in html
    assert 'data-testid="action-report-as-unauthorised"' in html
    assert 'data-testid="action-send-notification"' in html
    assert 'data-testid="action-cancel"' not in html

    assert "€5,000.00" in html
    assert "Atelier Moreau SARL · FR" in html
    assert "FR76 3000 6000 0112 3456 7890 189" in html
    assert "INV-2026-0931" in html
    assert "29 Sep 2026 17:48 IST" in html
    assert "30 Sep 2026 14:12 IST" in html
    assert "Online banking" in html
    assert "International transfer" in html


def test_pending_transfer_offers_cancel_and_no_settlement_warning(asha: TestClient) -> None:
    html = asha.get("/transfers/TRF-000118").text

    assert 'data-testid="transfer-status-badge">Pending</span>' in html
    assert 'data-testid="cancellation-unavailable-message"' not in html
    assert 'data-testid="action-cancel"' in html
    assert "btn-danger" in html


def test_policy_link_resolves(asha: TestClient) -> None:
    response = asha.get("/policies/P02")
    assert response.status_code == 200
    assert "P02 · Settlement Policy" in response.text


def test_action_buttons_land_on_a_placeholder(asha: TestClient) -> None:
    response = asha.get("/transfers/TRF-000101/actions/check-recovery-eligibility")
    assert response.status_code == 200
    assert "Check recovery eligibility · TRF-000101" in response.text


# ----------------------------------------------------------------- signed out


@pytest.mark.parametrize(
    "path",
    [
        "/dashboard",
        "/customers",
        "/customers/CUS-0017",
        "/transfers",
        "/transfers/TRF-000101",
        "/policies/P02",
    ],
)
def test_screens_require_authentication(path: str) -> None:
    client = TestClient(app, follow_redirects=False)
    response = client.get(path)
    assert response.status_code == 302
    assert response.headers["location"] == "/login"
