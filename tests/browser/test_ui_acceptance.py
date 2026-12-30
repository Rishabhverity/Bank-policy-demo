"""One browser test per UI acceptance criterion (spec section 7), named with its AC id.

AC-6, AC-7, AC-9 and AC-10 are API behaviours and are covered in tests/test_api.py.
At snapshot C1 (the Settled badge reads Completed) exactly one test here fails:
test_ac01_settled_badge.
"""

from __future__ import annotations

import re

from playwright.sync_api import expect

STATUSES = {"Pending", "Settled", "Scheduled", "Executed", "Cancelled", "Returned"}


def test_ac01_settled_badge(sign_in) -> None:
    page = sign_in("asha")
    page.goto("/transfers/TRF-000101")
    expect(page.get_by_test_id("transfer-status-badge")).to_have_text("Settled")


def test_ac01_every_status_badge_uses_the_exact_labels(sign_in) -> None:
    page = sign_in("asha")
    for transfer_id in ("TRF-000118", "TRF-000072", "TRF-000006", "TRF-000041", "TRF-000005"):
        page.goto(f"/transfers/{transfer_id}")
        assert page.get_by_test_id("transfer-status-badge").inner_text().strip() in STATUSES


def test_ac02_settled_international_offers_recovery_not_cancel(sign_in) -> None:
    page = sign_in("asha")
    page.goto("/transfers/TRF-000101")
    expect(page.get_by_test_id("action-cancel")).to_have_count(0)
    message = page.get_by_test_id("cancellation-unavailable-message")
    expect(message).to_contain_text("Standard cancellation is not available after settlement.")
    expect(message.locator('a[href$="/policies/P02"]')).to_be_visible()
    expect(page.get_by_test_id("action-check-recovery-eligibility")).to_be_visible()


def test_ac03_pending_international_offers_cancel(sign_in) -> None:
    page = sign_in("asha")
    page.goto("/transfers/TRF-000118")
    expect(page.get_by_test_id("transfer-status-badge")).to_have_text("Pending")
    expect(page.get_by_test_id("action-cancel")).to_be_visible()


def test_ac04_scheduled_domestic_offers_cancel_executed_and_instant_do_not(sign_in) -> None:
    page = sign_in("asha")
    page.goto("/transfers/TRF-000072")  # domestic scheduled for 2 Oct, before its date
    expect(page.get_by_test_id("action-cancel")).to_be_visible()
    for transfer_id in ("TRF-000007", "TRF-000006"):  # executed scheduled, instant
        page.goto(f"/transfers/{transfer_id}")
        expect(page.get_by_test_id("transfer-status-badge")).to_have_text("Executed")
        expect(page.get_by_test_id("action-cancel")).to_have_count(0)


def test_ac05_cancel_needs_reason_and_confirmation_then_shows_reference_and_audits(sign_in, fresh_state) -> None:
    page = sign_in("asha")
    page.goto("/transfers/TRF-000118")
    page.get_by_test_id("action-cancel").click()
    expect(page.get_by_test_id("cancel-modal")).to_be_visible()
    page.get_by_test_id("cancel-reason").select_option("Duplicate payment")
    page.get_by_test_id("cancel-submit").click()  # not confirmed
    expect(page.get_by_test_id("cancel-error")).to_contain_text("CONFIRMATION_REQUIRED")
    page.get_by_test_id("cancel-reason").select_option("Duplicate payment")
    page.get_by_test_id("cancel-confirm").check()
    page.get_by_test_id("cancel-submit").click()
    expect(page.get_by_test_id("transfer-status-badge")).to_have_text("Cancelled")
    expect(page.get_by_test_id("cancellation-reference")).to_have_text("CXL-000118")

    lead = sign_in("chitra")
    lead.goto("/audit")
    rows = lead.locator("tr", has_text="TRF-000118").filter(has_text="transfer.cancel")
    expect(rows).to_have_count(1)


def test_ac08_eligibility_lists_every_failing_reason_or_says_eligible(sign_in, fresh_state) -> None:
    ben = sign_in("ben")
    ben.goto("/transfers/TRF-000036/recovery")  # settled 9 days ago, no case, not flagged
    expect(ben.get_by_test_id("eligibility-verdict")).to_contain_text("Eligible for a recovery request")

    asha = sign_in("asha")
    asha.goto("/transfers/TRF-000101/recovery")  # S0 has an open recovery case on it
    expect(asha.get_by_test_id("eligibility-reason-codes")).to_contain_text("CASE_ALREADY_OPEN")
    asha.goto("/transfers/TRF-000014/recovery")  # settled in June: outside 90 days
    expect(asha.get_by_test_id("eligibility-reason-codes")).to_contain_text("RECOVERY_WINDOW_EXPIRED")


def test_ac11_only_a_team_lead_approves_a_case_above_10000_eur(sign_in, fresh_state) -> None:
    asha = sign_in("asha")
    asha.goto("/cases/CAS-000009")  # recovery on TRF-000164, 12,800 EUR
    expect(asha.get_by_test_id("approval-notice")).to_be_visible()
    expect(asha.get_by_test_id("case-approve")).to_have_count(0)

    lead = sign_in("chitra")
    lead.goto("/cases/CAS-000009")
    lead.get_by_test_id("case-approve").click()
    expect(lead.get_by_test_id("case-status-badge")).to_have_text("Open")


def test_ac12_report_unauthorised_flags_and_opens_a_high_priority_case(sign_in, fresh_state) -> None:
    page = sign_in("asha")
    page.goto("/transfers/TRF-000014")
    page.get_by_test_id("action-report-as-unauthorised").click()
    expect(page.get_by_test_id("fraud-flag-badge")).to_be_visible()
    page.get_by_test_id("action-open-fraud-case").click()
    expect(page).to_have_url(re.compile(r"/cases/CAS-\d+"))
    expect(page.get_by_test_id("case-record")).to_contain_text("High")


def test_ac13_flagged_transfer_disables_cancel_and_recovery_and_points_to_the_case(sign_in) -> None:
    page = sign_in("asha")
    page.goto("/transfers/TRF-000187")
    for key in ("action-cancel", "action-check-recovery-eligibility"):
        expect(page.get_by_test_id(key)).to_have_attribute("aria-disabled", "true")
    expect(page.get_by_test_id("fraud-alert").locator('a[href$="/cases/CAS-000011"]')).to_be_visible()
    expect(page.get_by_test_id("action-open-fraud-case")).to_be_visible()


def test_ac14_only_a_team_lead_clears_the_flag_with_a_note_and_it_is_audited(sign_in, fresh_state) -> None:
    asha = sign_in("asha")
    asha.goto("/transfers/TRF-000187")
    expect(asha.get_by_test_id("clear-fraud-flag")).to_have_count(0)

    lead = sign_in("chitra")
    lead.goto("/transfers/TRF-000187")
    lead.get_by_test_id("action-clear-fraud-flag").click()  # no note
    expect(lead.get_by_test_id("transfer-error")).to_contain_text("CLEAR_NOTE_REQUIRED")
    lead.get_by_test_id("clear-fraud-note").fill("Customer confirmed the payment on the call.")
    lead.get_by_test_id("action-clear-fraud-flag").click()
    expect(lead.get_by_test_id("fraud-flag-badge")).to_have_count(0)
    lead.goto("/audit")
    expect(lead.locator("tr", has_text="TRF-000187").filter(has_text="fraud_flag.clear")).to_have_count(1)


def test_ac15_notification_from_an_approved_template_previewed_and_queued(sign_in, fresh_state) -> None:
    page = sign_in("asha")
    page.goto("/notifications?customer_id=CUS-0017&transfer_id=TRF-000101&template_id=NT-01")
    expect(page.get_by_test_id("placeholders-filled")).to_be_visible()
    preview = page.get_by_test_id("notification-preview").inner_text()
    assert "{" not in preview and "Lena Hoffmann" in preview
    expect(page.locator("textarea")).to_have_count(0)  # no free-text body
    page.get_by_test_id("queue-notification-button").click()
    expect(page.get_by_test_id("notification-queued")).to_be_visible()


def test_ac16_agents_see_current_approved_versions_team_leads_see_all_labelled(sign_in) -> None:
    asha = sign_in("asha")
    asha.goto("/policies")
    table = asha.get_by_test_id("policy-table")
    expect(table).not_to_contain_text("Draft")
    expect(table).not_to_contain_text("Superseded")
    expect(asha.get_by_test_id("show-all-versions")).to_have_count(0)

    lead = sign_in("chitra")
    lead.goto("/policies")
    lead.get_by_test_id("show-all-versions").check()
    expect(lead.get_by_test_id("policy-table")).to_contain_text("Draft")
    expect(lead.get_by_test_id("policy-table")).to_contain_text("Superseded")


def test_ac17_policy_page_shows_id_title_version_dates_and_status(sign_in) -> None:
    page = sign_in("asha")
    page.goto("/policies/P02")
    expect(page.get_by_test_id("policy-detail")).to_contain_text("P02 Final settlement rule · version 2.0")
    table = page.get_by_test_id("policy-table")
    for heading in ("Effective from", "Effective to", "Approval"):
        expect(table).to_contain_text(heading)
    expect(page.get_by_test_id("policy-approval-badge").first).to_have_text("Approved")
