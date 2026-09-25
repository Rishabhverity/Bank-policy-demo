"""Jinja2 environment and the context every page shares."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from fastapi.templating import Jinja2Templates
from starlette.requests import Request

from app import __version__, clock, formatting
from app.auth import SessionUser, csrf_token
from app.config import get_settings

TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"

templates = Jinja2Templates(directory=str(TEMPLATES_DIR))
templates.env.filters.update(
    {
        "money": formatting.money,
        "type_label": formatting.type_label,
        "business_line": formatting.business_line_label,
        "day_month": formatting.day_month,
        "day_month_time": formatting.day_month_time,
        "full_date": formatting.full_date,
        "full_date_time": formatting.full_date_time,
        "full_stamp": formatting.full_stamp,
        "clock_time": formatting.clock_time,
        "date_only": formatting.date_only,
        "long_date": formatting.long_date,
        "audit_stamp": formatting.audit_stamp,
        "audit_payload": formatting.audit_payload,
        "badge_slug": formatting.badge_slug,
    }
)


@dataclass(frozen=True)
class NavItem:
    key: str
    label: str
    href: str
    team_lead_only: bool = False
    #: When set, the item is shown only when BP_MODE is one of these values.
    modes: frozenset[str] | None = None


NAV_ITEMS: tuple[NavItem, ...] = (
    NavItem("dashboard", "Dashboard", "/dashboard"),
    NavItem("customers", "Customers", "/customers"),
    NavItem("transfers", "Transfers", "/transfers"),
    NavItem("cases", "Cases", "/cases"),
    NavItem("notifications", "Notifications", "/notifications"),
    NavItem("policies", "Policies", "/policies"),
    NavItem(
        "assistant",
        "Assistant",
        "/assistant",
        modes=frozenset({"rag", "agent", "multi_agent"}),
    ),
    NavItem("audit", "Audit", "/audit", team_lead_only=True),
)


def url_for_path(path: str) -> str:
    """Prefix an application path with BP_BASE_PATH when one is configured."""
    base = get_settings().base_path.rstrip("/")
    if not path.startswith("/"):
        path = "/" + path
    return f"{base}{path}" if base else path


def visible_nav(user: SessionUser | None, active_key: str | None) -> list[dict]:
    if user is None:
        return []
    mode = get_settings().mode
    items = []
    for item in NAV_ITEMS:
        if item.team_lead_only and not user.is_team_lead:
            continue
        if item.modes is not None and mode not in item.modes:
            continue
        items.append(
            {
                "key": item.key,
                "label": item.label,
                "href": url_for_path(item.href),
                "active": item.key == active_key,
            }
        )
    return items


def footer_context(request: Request) -> dict:
    settings = get_settings()
    return {
        "mode": settings.mode,
        "state": settings.state,
        "clock_label": clock.format_clock_label(),
        "version": __version__,
        "request_id": getattr(request.state, "request_id", "-"),
    }


def page_context(
    request: Request,
    *,
    user: SessionUser | None = None,
    active_nav: str | None = None,
    **extra: object,
) -> dict:
    """Build the template context shared by every rendered page."""
    context: dict = {
        "request": request,
        "user": user,
        "nav_items": visible_nav(user, active_nav),
        "csrf_token": csrf_token(request),
        "url": url_for_path,
        "static_url": lambda name: url_for_path(f"/static/{name}"),
        "footer": footer_context(request),
    }
    context.update(extra)
    return context


def render(
    request: Request,
    template_name: str,
    *,
    user: SessionUser | None = None,
    active_nav: str | None = None,
    status_code: int = 200,
    **extra: object,
):
    return templates.TemplateResponse(
        request,
        template_name,
        page_context(request, user=user, active_nav=active_nav, **extra),
        status_code=status_code,
    )
