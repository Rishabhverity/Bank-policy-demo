"""Unit tests for BR-01 to BR-04 decision helpers."""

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
