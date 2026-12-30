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


@pytest.fixture
def chitra() -> TestClient:
    return sign_in("chitra")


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

    assert '<p class="stat-value" data-testid="counter-my-open-cases">5</p>' in html
    assert '<p class="stat-value" data-testid="counter-awaiting-approval">1</p>' in html
    assert 'data-testid="counter-fraud-open">2</p>' in html
    assert "Visible to team leads for action" in html


def test_dashboard_lists_my_open_cases_newest_first(asha: TestClient) -> None:
    html = asha.get("/dashboard").text
    table = html.split('data-testid="my-open-cases"')[1].split("</section>")[0]

    assert _ids(table, "CAS") == [
        "CAS-000013",
        "CAS-000012",
        "CAS-000011",
        "CAS-000009",
        "CAS-000006",
    ]
    assert _ids(table, "TRF") == [
        "TRF-000101",
        "TRF-000233",
        "TRF-000187",
        "TRF-000164",
        "TRF-000121",
    ]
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
    listing = asha.get("/transfers").text
    assert 'type="date"' in listing
    assert 'data-testid="filter-date-from"' in listing
    assert 'data-testid="filter-date-to"' in listing
    assert 'value="2026-09-01"' in listing
    assert 'value="2026-10-01"' in listing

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

    windowed = asha.get("/transfers?date_from=2026-09-01&date_to=2026-10-01").text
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

    # The badge text is AC-1 and is owned by the browser test test_ac01_settled_badge, so
    # that at snapshot C1 (badge reads "Completed") exactly that one test fails.
    assert 'data-testid="transfer-status-badge"' in html
    assert 'data-testid="cancellation-unavailable-message"' in html
    assert "Standard cancellation is not available after settlement." in html
    assert "This transfer settled on 30 Sep 2026." in html
    assert 'href="/policies/P02">P02 Final settlement rule</a>' in html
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


def test_fraud_flagged_transfer_disables_cancel_and_recovery(asha: TestClient) -> None:
    html = asha.get("/transfers/TRF-000187").text

    assert 'data-testid="fraud-alert"' in html
    assert 'data-testid="fraud-flag-badge"' in html
    assert 'data-testid="action-check-recovery-eligibility"' in html
    assert 'data-testid="action-cancel"' in html
    assert html.count("is-disabled") >= 2
    assert 'data-testid="action-open-fraud-case"' in html
    assert 'data-testid="clear-fraud-flag"' not in html
    assert 'href="/transfers/TRF-000187/recovery"' not in html.split('data-testid="transfer-actions"')[1].split("</section>")[0]


def test_team_lead_can_clear_fraud_flag(chitra: TestClient, asha: TestClient) -> None:
    page = chitra.get("/transfers/TRF-000187")
    assert 'data-testid="clear-fraud-flag"' in page.text
    assert 'data-testid="action-clear-fraud-flag"' in page.text

    token = CSRF_PATTERN.search(page.text).group(1)
    missing = chitra.post(
        "/transfers/TRF-000187/fraud-flag/clear",
        data={"csrf_token": token, "note": ""},
    )
    assert missing.status_code == 422
    assert "CLEAR_NOTE_REQUIRED" in missing.text
    assert 'data-testid="fraud-flag-badge"' in missing.text

    forbidden = asha.post(
        "/transfers/TRF-000187/fraud-flag/clear",
        data={
            "csrf_token": CSRF_PATTERN.search(asha.get("/transfers/TRF-000187").text).group(1),
            "note": "Customer confirmed the payment.",
        },
    )
    assert forbidden.status_code == 403
    assert "FORBIDDEN_ROLE" in forbidden.text

    cleared = chitra.post(
        "/transfers/TRF-000187/fraud-flag/clear",
        data={
            "csrf_token": CSRF_PATTERN.search(chitra.get("/transfers/TRF-000187").text).group(1),
            "note": "Customer confirmed the payment on the call.",
        },
    )
    assert cleared.status_code == 303
    assert cleared.headers["location"] == "/transfers/TRF-000187"

    after = chitra.get("/transfers/TRF-000187").text
    assert 'data-testid="fraud-flag-badge"' not in after
    assert 'data-testid="fraud-alert"' not in after
    assert 'data-testid="clear-fraud-flag"' not in after

    audit = chitra.get("/audit").text
    assert "fraud_flag.clear" in audit
    assert "TRF-000187" in audit

    # Restore S0 so later tests and tools still see the seeded fraud flag.
    seed_state("S0")


def test_policy_link_resolves(asha: TestClient) -> None:
    response = asha.get("/policies/P02")
    assert response.status_code == 200
    assert "P02 Final settlement rule · version 2.0" in response.text
    assert 'data-testid="policy-body"' in response.text
    assert "final settlement" in response.text.lower()


def test_send_notification_opens_compose(asha: TestClient) -> None:
    response = asha.get("/transfers/TRF-000101/actions/send-notification")
    assert response.status_code == 303
    assert response.headers["location"].startswith("/notifications?")

    page = asha.get("/notifications?customer_id=CUS-0017&transfer_id=TRF-000101")
    assert page.status_code == 200
    assert "Send a notification" in page.text
    assert 'data-testid="template-NT-02"' in page.text
    assert 'data-testid="notification-preview"' in page.text
    assert "There is no free-text body." in page.text
    assert "CAS-000013 · Recovery · TRF-000101" in page.text
    assert "All placeholders filled" in page.text
    assert "Lena Hoffmann" in page.text
    assert "€5,000.00" in page.text


def test_policy_library_hides_drafts_from_agents(asha: TestClient) -> None:
    html = asha.get("/policies").text
    assert "Policy library" in html
    assert "P02" in html
    assert "Draft" not in html
    assert "Superseded" not in html
    assert "P02 Final settlement rule · version 2.0" in html
    assert "All lines · IN, EU" in html
    for policy_id in ("P01", "P02", "P03", "P04", "P05", "P06", "P07", "P08", "P09", "P10", "P11"):
        assert policy_id in html
    assert "Withdrawn" in html
    assert "Card dispute intake" in html


def test_team_lead_sees_draft_versions(chitra: TestClient) -> None:
    html = chitra.get("/policies?show_all=1").text
    assert 'data-testid="show-all-versions"' in html
    assert "Draft" in html
    assert "Superseded" in html
    assert "You are a team lead" in html
    assert 'class="badge badge--draft"' in html
    assert 'class="badge badge--superseded"' in html


def test_queue_notification_writes_audit(asha: TestClient, chitra: TestClient) -> None:
    page = asha.get("/notifications?customer_id=CUS-0017&template_id=NT-01")
    token = CSRF_PATTERN.search(page.text).group(1)
    response = asha.post(
        "/notifications",
        data={
            "csrf_token": token,
            "customer_id": "CUS-0017",
            "case_id": "",
            "transfer_id": "TRF-000101",
            "template_id": "NT-01",
        },
    )
    assert response.status_code == 303
    assert "/notifications?" in response.headers["location"]
    assert "queued=NTF-" in response.headers["location"]

    audit = chitra.get("/audit").text
    assert "notification.queue" in audit
    assert "NTF-" in audit


def test_audit_is_team_lead_only(asha: TestClient, chitra: TestClient) -> None:
    denied = asha.get("/audit")
    assert denied.status_code == 302
    assert denied.headers["location"] == "/dashboard"

    page = chitra.get("/audit")
    assert page.status_code == 200
    assert "Audit log" in page.text
    assert 'data-testid="audit-table"' in page.text
    assert "case.create" in page.text
    assert "CAS-000013" in page.text
    assert "7f3a9c2e" in page.text
    assert "One entry per state change" in page.text


# ----------------------------------------------------------------- assistant


def test_assistant_hidden_in_conventional_mode(asha: TestClient, monkeypatch) -> None:
    monkeypatch.setenv("BP_MODE", "conventional")
    from app.config import get_settings

    get_settings.cache_clear()
    try:
        dash = asha.get("/dashboard").text
        assert 'data-testid="nav-assistant"' not in dash
        fenced = asha.get("/assistant")
        assert fenced.status_code == 403
        assert "Assistant not available" in fenced.text
    finally:
        monkeypatch.delenv("BP_MODE", raising=False)
        get_settings.cache_clear()


def test_assistant_rag_in_rag_mode(asha: TestClient, monkeypatch) -> None:
    monkeypatch.setenv("BP_MODE", "rag")
    from app.config import get_settings

    get_settings.cache_clear()
    try:
        page = asha.get("/assistant")
        assert page.status_code == 200
        html = page.text
        assert 'data-testid="nav-assistant"' in html
        assert "Policy assistant" in html
        assert "Evidence used" in html
        assert "Insufficient approved policy evidence" in html
        assert 'data-testid="ask-input"' in html

        token = CSRF_PATTERN.search(html).group(1)
        asked = asha.post(
            "/assistant/ask",
            data={
                "csrf_token": token,
                "question": (
                    "A customer sent €5,000 internationally yesterday. "
                    "The transaction shows settled. Can it still be cancelled?"
                ),
            },
        )
        assert asked.status_code == 200
        assert "[P02]" in asked.text or "cite-P02" in asked.text
        assert "P02-v2.0-01" in asked.text
        assert "RUN-" in asked.text

        agent = asha.get("/assistant/agent/RUN-000312")
        assert agent.status_code == 403
        assert "Agent Mode not available" in agent.text
    finally:
        monkeypatch.delenv("BP_MODE", raising=False)
        get_settings.cache_clear()


def test_assistant_agent_run_in_agent_mode(asha: TestClient, monkeypatch) -> None:
    monkeypatch.setenv("BP_MODE", "agent")
    from app.config import get_settings

    get_settings.cache_clear()
    try:
        seed_state("S0")
        page = asha.get("/assistant/agent/new")
        assert page.status_code == 200
        assert 'data-testid="agent-goal-form"' in page.text
        token = CSRF_PATTERN.search(page.text).group(1)
        started = asha.post(
            "/assistant/agent",
            data={"csrf_token": token, "goal": "Recover settled transfer TRF-000060 for the customer"},
            follow_redirects=False,
        )
        assert started.status_code == 303
        location = started.headers["location"]
        assert "/assistant/agent/RUN-" in location

        run_page = asha.get(location)
        assert run_page.status_code == 200
        html = run_page.text
        assert 'data-testid="agent-plan"' in html
        assert "raise_recovery_request" in html
        assert 'data-testid="approval-panel"' in html

        token = CSRF_PATTERN.search(html).group(1)
        run_id = location.rstrip("/").rsplit("/", 1)[-1]
        approved = asha.post(
            f"/assistant/agent/{run_id}/approve", data={"csrf_token": token, "decision": "approve"}, follow_redirects=True
        )
        assert approved.status_code == 200
        assert 'data-testid="ledger-cases"' in approved.text and "TRF-000060" in approved.text
    finally:
        monkeypatch.delenv("BP_MODE", raising=False)
        get_settings.cache_clear()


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
        "/notifications",
        "/cases",
        "/assistant",
    ],
)
def test_screens_require_authentication(path: str) -> None:
    client = TestClient(app, follow_redirects=False)
    response = client.get(path)
    assert response.status_code == 302
    assert response.headers["location"] == "/login"
