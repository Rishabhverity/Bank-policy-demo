"""Display helpers for the server-rendered screens.

Registered as Jinja filters in app.templating, so templates never format money or
dates inline. Everything that shows a time converts through the business clock.
"""

from __future__ import annotations

import re
from datetime import date, datetime

from app import clock

CURRENCY_SYMBOLS = {"EUR": "€", "GBP": "£", "INR": "₹", "USD": "$"}

TRANSFER_TYPE_LABELS = {
    "international": "International",
    "domestic_scheduled": "Domestic scheduled",
    "domestic_instant": "Domestic instant",
}

JURISDICTION_LABELS = {"IN": "India", "EU": "EU"}

_NON_SLUG = re.compile(r"[^a-z0-9]+")


def money(amount_minor: int | None, currency: str) -> str:
    """'€5,000.00' from (500000, 'EUR'). Integer maths only."""
    if amount_minor is None:
        return "—"
    symbol = CURRENCY_SYMBOLS.get(currency, f"{currency} ")
    units, minor = divmod(abs(int(amount_minor)), 100)
    sign = "-" if amount_minor < 0 else ""
    return f"{sign}{symbol}{units:,}.{minor:02d}"


def type_label(value: str | None) -> str:
    if not value:
        return "—"
    return TRANSFER_TYPE_LABELS.get(value, value.replace("_", " ").capitalize())


def business_line_label(value: str | None) -> str:
    return value.title() if value else "—"


def day_month(moment: datetime | None) -> str:
    """'30 Sep' in the display timezone."""
    if moment is None:
        return "—"
    return f"{clock.to_display(moment):%d %b}"


def day_month_time(moment: datetime | None) -> str:
    """'30 Sep 14:12' in the display timezone."""
    if moment is None:
        return "—"
    return f"{clock.to_display(moment):%d %b %H:%M}"


def full_date(moment: datetime | None) -> str:
    """'30 Sep 2026' in the display timezone."""
    if moment is None:
        return "—"
    return f"{clock.to_display(moment):%d %b %Y}"


def full_date_time(moment: datetime | None) -> str:
    """'29 Sep 2026 17:48' in the display timezone."""
    if moment is None:
        return "—"
    return f"{clock.to_display(moment):%d %b %Y %H:%M}"


def full_stamp(moment: datetime | None) -> str:
    """'29 Sep 2026 17:48 IST' in the display timezone."""
    if moment is None:
        return "—"
    local = clock.to_display(moment)
    return f"{local:%d %b %Y %H:%M} {local:%Z}"


def clock_time(moment: datetime | None) -> str:
    """'09:02 IST' in the display timezone, for same-day stamps."""
    if moment is None:
        return "—"
    local = clock.to_display(moment)
    return f"{local:%H:%M} {local:%Z}"


def date_only(value: date | None) -> str:
    """'14 Mar 2021' from a plain date."""
    if value is None:
        return "—"
    return f"{value:%d %b %Y}"


def long_date(moment: datetime | None) -> str:
    """'29 September 2026' for notification preview placeholders."""
    if moment is None:
        return "—"
    return f"{clock.to_display(moment):%d %B %Y}"


def audit_stamp(moment: datetime | None) -> str:
    """'01 Oct 09:04:11' for the audit log."""
    if moment is None:
        return "—"
    return f"{clock.to_display(moment):%d %b %H:%M:%S}"


def audit_payload(value: dict | None) -> str:
    """Compact 'key: value, …' for the audit before/after columns."""
    if not value:
        return "—"
    parts = []
    for key, item in value.items():
        if isinstance(item, bool):
            parts.append(f"{key}: {'true' if item else 'false'}")
        elif isinstance(item, (list, dict)):
            parts.append(f"{key}: {item}")
        else:
            text = str(item).replace("T", " ")
            parts.append(f"{key}: {text}")
    return ", ".join(parts)


def badge_slug(label: str | None) -> str:
    """'Awaiting approval' -> 'awaiting-approval', for the badge CSS class."""
    if not label:
        return "unknown"
    return _NON_SLUG.sub("-", label.strip().lower()).strip("-") or "unknown"
