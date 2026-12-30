"""Business clock. Nothing else may read the system clock."""

from __future__ import annotations

from datetime import date, datetime, time, timezone
from zoneinfo import ZoneInfo

from app.config import get_settings

_IST = ZoneInfo("Asia/Kolkata")


def now() -> datetime:
    """Return the current business time as an aware UTC datetime."""
    settings = get_settings()
    if settings.fixed_now:
        value = datetime.fromisoformat(settings.fixed_now)
        if value.tzinfo is None:
            value = value.replace(tzinfo=_IST)
        return value.astimezone(timezone.utc)
    return datetime.now(timezone.utc)


def now_display() -> datetime:
    """Return the current business time in the configured display timezone."""
    settings = get_settings()
    return now().astimezone(ZoneInfo(settings.timezone))


def to_display(moment: datetime) -> datetime:
    """Convert a stored (UTC) timestamp into the configured display timezone."""
    settings = get_settings()
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(ZoneInfo(settings.timezone))


def day_start(day: date) -> datetime:
    """First instant of the given local day, as UTC."""
    zone = ZoneInfo(get_settings().timezone)
    return datetime.combine(day, time.min, tzinfo=zone).astimezone(timezone.utc)


def day_end(day: date) -> datetime:
    """Last instant of the given local day, as UTC."""
    zone = ZoneInfo(get_settings().timezone)
    return datetime.combine(day, time.max, tzinfo=zone).astimezone(timezone.utc)


def format_clock_label() -> str:
    """Footer clock label (date only), e.g. '01 Oct 2026 IST'."""
    local = now_display()
    return local.strftime("%d %b %Y IST")


def wall_now() -> datetime:
    """Real UTC time, ignoring BP_FIXED_NOW. Only for metering model usage: billing
    periods are real even when the business clock is frozen for the exercises."""
    return datetime.now(timezone.utc)
