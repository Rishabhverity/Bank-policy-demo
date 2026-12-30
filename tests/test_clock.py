"""Phase 1 unit tests for the business clock."""

from datetime import timezone

from app.clock import format_clock_label, now


def test_fixed_clock_is_1_oct_2026_ist() -> None:
    assert format_clock_label() == "01 Oct 2026 IST"
    assert ":" not in format_clock_label()
    utc = now()
    assert utc.tzinfo is not None
    assert utc.astimezone(timezone.utc).isoformat() == "2026-10-01T03:30:00+00:00"
