"""Billing views over the model-usage ledger: windows, per-candidate summaries, CSV."""

from __future__ import annotations

import csv
import io
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from app import clock
from app.config import get_settings
from app.genai import metering

SUMMARY_COLUMNS = (
    "user_id", "username", "display_name", "calls", "prompt_tokens", "completion_tokens",
    "total_tokens", "cost", "currency", "estimated_calls", "failed_calls", "first_at", "last_at",
)
CALL_COLUMNS = (
    "id", "at", "user_id", "run_id", "request_id", "purpose", "call_type", "provider", "model", "attempt",
    "status", "prompt_tokens", "completion_tokens", "total_tokens", "usage_source", "latency_ms", "cost", "currency", "rate_card", "detail",
)


def window(date_from: str | None, date_to: str | None) -> tuple[datetime, datetime, str]:
    """Inclusive local-date range -> [start, end) in UTC wall-clock time."""
    zone = ZoneInfo(get_settings().timezone)
    today = clock.wall_now().astimezone(zone).date()
    first = date.fromisoformat(date_from) if date_from else today
    last = date.fromisoformat(date_to) if date_to else first
    if last < first:
        first, last = last, first
    start = datetime.combine(first, time.min, tzinfo=zone)
    end = datetime.combine(last + timedelta(days=1), time.min, tzinfo=zone)
    label = first.isoformat() if first == last else f"{first.isoformat()} to {last.isoformat()}"
    return start, end, label


def _fmt(value):
    if isinstance(value, datetime):
        return value.astimezone(ZoneInfo(get_settings().timezone)).isoformat(timespec="seconds")
    return value


def summary_csv(db: Session, start: datetime, end: datetime, user_id: str | None = None) -> str:
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(SUMMARY_COLUMNS)
    for row in metering.summary(db, start=start, end=end, user_id=user_id):
        writer.writerow([_fmt(row[c]) for c in SUMMARY_COLUMNS])
    return out.getvalue()


def calls_csv(db: Session, start: datetime, end: datetime, user_id: str | None = None) -> str:
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(CALL_COLUMNS)
    for row in metering.rows(db, start=start, end=end, user_id=user_id):
        writer.writerow([_fmt(getattr(row, c)) for c in CALL_COLUMNS])
    return out.getvalue()
