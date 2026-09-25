"""Training-defect switchboard: SD-01 and SD-02 alter known rules when enabled."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app import clock, rules
from app.config import get_settings
from app.defects import SD_01_WRONG_RECOVERY_WINDOW, SD_02_LOW_APPROVAL_THRESHOLD


def _transfer(**kwargs):
    defaults = dict(
        type="international",
        status="Settled",
        fraud_flag=False,
        settled_at=clock.now(),
        scheduled_for=None,
    )
    defaults.update(kwargs)
    return SimpleNamespace(**defaults)


@pytest.fixture(autouse=True)
def _clear_settings_cache():
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_sd01_off_keeps_90_day_window(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BP_DEFECTS", "")
    get_settings.cache_clear()
    # Settled exactly 90 days before the fixed clock (same as TRF-000060).
    settled = clock.now() - __import__("datetime").timedelta(days=90)
    eligibility = rules.evaluate_recovery(_transfer(settled_at=settled))
    assert eligibility.eligible
    assert "RECOVERY_WINDOW_EXPIRED" not in eligibility.reason_codes


def test_sd01_on_uses_60_day_window(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BP_DEFECTS", SD_01_WRONG_RECOVERY_WINDOW)
    get_settings.cache_clear()
    settled = clock.now() - __import__("datetime").timedelta(days=90)
    eligibility = rules.evaluate_recovery(_transfer(settled_at=settled))
    assert not eligibility.eligible
    assert "RECOVERY_WINDOW_EXPIRED" in eligibility.reason_codes
    assert rules.recovery_window_days() == 60


def test_sd02_lowers_approval_threshold(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BP_DEFECTS", "")
    get_settings.cache_clear()
    # EUR 5,000 is below the normal 10,000 threshold.
    assert not rules.needs_approval(500_000, "EUR")

    monkeypatch.setenv("BP_DEFECTS", SD_02_LOW_APPROVAL_THRESHOLD)
    get_settings.cache_clear()
    assert rules.needs_approval(500_000, "EUR")
    assert rules.approval_threshold_eur_minor() == 500_000


def test_version_lists_active_defects(monkeypatch: pytest.MonkeyPatch) -> None:
    from fastapi.testclient import TestClient

    from app.main import app

    monkeypatch.setenv("BP_DEFECTS", f"{SD_01_WRONG_RECOVERY_WINDOW},{SD_02_LOW_APPROVAL_THRESHOLD}")
    get_settings.cache_clear()
    client = TestClient(app)
    body = client.get("/version").json()
    assert body["active_training_defects"] == [
        SD_01_WRONG_RECOVERY_WINDOW,
        SD_02_LOW_APPROVAL_THRESHOLD,
    ]
