"""Unit tests for the BR-01, BR-04 and BR-07 decision helpers."""

from __future__ import annotations

from types import SimpleNamespace

from app import clock, rules


def _transfer(**kwargs):
    defaults = dict(
        type="international",
        status="Pending",
        fraud_flag=False,
        settled_at=None,
        scheduled_for=None,
    )
    defaults.update(kwargs)
    return SimpleNamespace(**defaults)


def test_br01_pending_international_cancellable() -> None:
    decision = rules.can_cancel(_transfer(status="Pending"))
    assert decision.allowed
    assert decision.policy_id == "P01"


def test_br01_settled_not_cancellable() -> None:
    decision = rules.can_cancel(_transfer(status="Settled", settled_at=clock.now()))
    assert not decision.allowed
    assert decision.code == "TRANSFER_NOT_CANCELLABLE"
    assert decision.policy_id == "P02"


def test_br04_eligible_when_all_conditions_met() -> None:
    settled = clock.now()
    eligibility = rules.evaluate_recovery(
        _transfer(status="Settled", settled_at=settled),
        open_case_id=None,
    )
    assert eligibility.eligible
    assert eligibility.reason_codes == []


def test_br04_lists_every_failure() -> None:
    eligibility = rules.evaluate_recovery(
        _transfer(type="domestic_instant", status="Executed", fraud_flag=True),
        open_case_id="CAS-000001",
    )
    assert not eligibility.eligible
    assert "NOT_INTERNATIONAL" in eligibility.reason_codes
    assert "NOT_SETTLED" in eligibility.reason_codes
    assert "FRAUD_FLAGGED" in eligibility.reason_codes
    assert "CASE_ALREADY_OPEN" in eligibility.reason_codes


def test_br07_exactly_10000_eur_needs_no_approval() -> None:
    """Spec 6.4: *above* 10,000 EUR equivalent. The boundary itself starts Open."""
    assert not rules.needs_approval(1_000_000, "EUR")
    assert rules.threshold_phrase(1_000_000, "EUR") == "at or below the 10,000 EUR approval threshold"


def test_br07_just_above_10000_eur_needs_approval() -> None:
    assert rules.needs_approval(1_000_001, "EUR")
    assert rules.threshold_phrase(1_000_001, "EUR") == "above the 10,000 EUR approval threshold"


def test_br07_threshold_is_in_eur_equivalent() -> None:
    assert rules.needs_approval(900_000, "GBP")  # 9,000 GBP is 10,620 EUR
    assert not rules.needs_approval(1_000_000, "USD")  # 10,000 USD is 9,200 EUR
