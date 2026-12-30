"""Jinja2 environment and the context every page shares."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from fastapi.templating import Jinja2Templates
from jinja2 import pass_context
from starlette.requests import Request

from app import __version__, clock, formatting
from app.auth import SessionUser, csrf_token
from app.config import get_settings

TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"
STATIC_DIR = Path(__file__).resolve().parent.parent / "static"


@lru_cache(maxsize=None)
def _static_version(name: str) -> str:
    """Short content hash of a static file, so browsers fetch it again after a change."""
    try:
        return hashlib.sha256((STATIC_DIR / name).read_bytes()).hexdigest()[:10]
    except OSError:
        return __version__


def static_url(name: str) -> str:
    return url_for_path(f"/static/{name}") + f"?v={_static_version(name)}"

def faults_visible(user: SessionUser | None) -> bool:
    """May this user see fault switches, pack names and fault codes?

    The trainer (team lead) always may. Participants may only while BP_SHOW_FAULTS is
    on (course build); for a course it is off and learners see the exercise alone
    (Seeded Defects Note O7: "If learners can see switch names, the defect hunt is spoiled").
    """
    if user is not None and user.is_team_lead:
        return True
    return bool(get_settings().show_faults)


@pass_context
def show_faults(context) -> bool:
    return faults_visible(context.get("user"))


@pass_context
def fault_labels(context, fault_ids) -> list[str]:
    """Fault switches as the signed-in user may see them.

    The trainer (team lead) sees the full name, e.g. TR-01.drop_compliance_on_transfer.
    Everyone else sees only the code, TR-01, so the name does not give the defect away
    (Seeded Defects Note O7).
    """
    user = context.get("user")
    ids = [str(f) for f in (fault_ids or [])]
    if user is not None and user.is_team_lead:
        return ids
    return [f.split(".", 1)[0] for f in ids]


#: A fault switch name such as TR-01.drop_compliance_on_transfer.
_FAULT_NAME = re.compile(r"^([A-Z]+-\d+)\.[a-z0-9_]+")


def _strip_fault_notes(value):
    """Drop notes that name a fault switch (\"TR-01.x: ...\"); shorten bare names to the code."""
    if isinstance(value, dict):
        return {k: _strip_fault_notes(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [
            _strip_fault_notes(v)
            for v in value
            if not (isinstance(v, str) and _FAULT_NAME.match(v) and ":" in v)
        ]
    if isinstance(value, str):
        match = _FAULT_NAME.match(value)
        if match and match.group(0) == value:
            return match.group(1)
    return value


#: "(NN = your participant number)" and similar, dropped once NN is filled in.
_NN_HINT = re.compile(r"\s*\(NN = your participant number\)")


@pass_context
def my_ids(context, value):
    """Fill the participant placeholders (TRF-9NN001, ACC-9NN01, CUS-1NNN) for the login.

    p07 sees TRF-907001, the transfer that exists for that login (app.genai.fixtures).
    A login without a participant number, such as the trainer, keeps the placeholders.
    """
    from app.genai import fixtures

    text = "" if value is None else str(value)
    user = context.get("user")
    n = fixtures.participant_number(user.username) if user is not None else None
    if n is None or "NN" not in text:
        return text
    text = _NN_HINT.sub("", text)
    text = text.replace("CUS-1NNN", f"CUS-{1000 + n}")
    return re.sub(r"\b(TRF|ACC)-9NN", lambda m: f"{m.group(1)}-9{n:02d}", text)


#: Run-record keys that say which faults were on (removed for participants when
#: BP_SHOW_FAULTS is off; the evidence of the defect itself stays).
_FAULT_KEYS = frozenset({
    "faults", "faults_active", "injected_faults", "forced_by_fault",
    "model_completion_before_injection", "exercise_parts", "exercise_control",
})


def _drop_fault_keys(value):
    if isinstance(value, dict):
        return {k: _drop_fault_keys(v) for k, v in value.items() if k not in _FAULT_KEYS}
    if isinstance(value, (list, tuple)):
        return [_drop_fault_keys(v) for v in value]
    return value


@pass_context
def fault_notes(context, value):
    """Run-record data as the signed-in user may see it.

    The trainer sees everything. Participants do not see the notes a seeded fault
    writes about itself (e.g. "TR-01.drop_compliance_on_transfer: COMPLIANCE omitted
    for domain post_settlement"), which would give the defect away; the evidence
    itself (segment C missing) stays on the page.
    """
    user = context.get("user")
    if user is not None and user.is_team_lead:
        return value
    value = _strip_fault_notes(value)
    return value if faults_visible(user) else _drop_fault_keys(value)


def guardrail_hint(guardrail: object | None) -> str:
    """Compact Runs-tab hint from payload.guardrail (no FP/FN scoring)."""
    if not isinstance(guardrail, dict):
        return "—"
    entries = list(guardrail.get("entries") or [])
    if not entries and not guardrail.get("model_called"):
        return "Not recorded"
    for entry in entries:
        if isinstance(entry, dict) and entry.get("layer") == "scope_classifier":
            verdict = entry.get("verdict") or "—"
            rule = entry.get("rule")
            return f"{verdict} · {rule}" if rule else str(verdict)
    if guardrail.get("model_called"):
        return "Model"
    return "—"


def guardrail_outcome(payload: object | None) -> str:
    """Input B actual outcome for a run payload."""
    if not isinstance(payload, dict) or not payload.get("guardrail"):
        return "—"
    from app.genai import guardrail as gr

    return gr.observe_run(payload)[0]


def guardrail_layer(payload: object | None) -> str:
    """Input B actual layer for a run payload."""
    if not isinstance(payload, dict) or not payload.get("guardrail"):
        return "—"
    from app.genai import guardrail as gr

    return gr.observe_run(payload)[1]


def scrub_run_export(payload: dict, *, for_trainer: bool) -> dict:
    """JSON export as the signed-in user may see it (Seeded Defects Note O7).

    Participants get fault codes only (not full switch names) and no guardrail.trainer;
    with BP_SHOW_FAULTS off, no fault keys at all.
    """
    import copy

    out = copy.deepcopy(payload)
    if for_trainer:
        return out
    out = _strip_fault_notes(out)
    workspace = out.get("workspace")
    if isinstance(workspace, dict) and "faults_active" in workspace:
        workspace["faults_active"] = [
            str(f).split(".", 1)[0] for f in (workspace.get("faults_active") or [])
        ]
    guardrail = out.get("guardrail")
    if isinstance(guardrail, dict):
        guardrail.pop("trainer", None)
    if not get_settings().show_faults:
        out = _drop_fault_keys(out)
    return out


templates = Jinja2Templates(directory=str(TEMPLATES_DIR))
templates.env.filters.update(
    {
        "money": formatting.money,
        "fault_labels": fault_labels,
        "fault_notes": fault_notes,
        "my_ids": my_ids,
        "guardrail_hint": guardrail_hint,
        "guardrail_outcome": guardrail_outcome,
        "guardrail_layer": guardrail_layer,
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
        "pretty": lambda value: __import__("json").dumps(value, indent=2, ensure_ascii=False, default=str),
        "pct": lambda value: "—" if value is None else f"{value * 100:.1f}%",
    }
)
templates.env.globals["show_faults"] = show_faults


@pass_context
def pinned_view(context, pinned):
    from app.genai import repeat_runner

    return repeat_runner.pinned_for_viewer(dict(pinned or {}), faults_visible(context.get("user"))).items()


templates.env.filters["pinned_view"] = pinned_view


@dataclass(frozen=True)
class NavItem:
    key: str
    label: str
    href: str
    team_lead_only: bool = False
    #: When set, the item is shown only when BP_MODE is one of these values.
    modes: frozenset[str] | None = None
    #: When set, the item is shown only when this check passes (e.g. a feature switch).
    when: Callable[[], bool] | None = None


def _testgen_available() -> bool:
    from app.routes.testgen_page import available  # lazy: the route module imports this one

    return available()


NAV_ITEMS: tuple[NavItem, ...] = (
    NavItem("dashboard", "Dashboard", "/dashboard"),
    NavItem("customers", "Customers", "/customers"),
    NavItem("transfers", "Transfers", "/transfers"),
    NavItem("cases", "Cases", "/cases"),
    NavItem("notifications", "Notifications", "/notifications"),
    NavItem(
        "knowledge",
        "Knowledge base",
        "/lab/knowledge-base",
        modes=frozenset({"rag", "agent", "multi_agent"}),
    ),
    NavItem(
        "assistant",
        "Assistant",
        "/assistant",
        modes=frozenset({"rag", "agent", "multi_agent"}),
    ),
    NavItem(
        "testgen",
        "Test cases",
        "/testgen",
        modes=frozenset({"rag", "agent", "multi_agent"}),
        when=lambda: _testgen_available(),
    ),
    NavItem(
        "lab",
        "Lab",
        "/lab",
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
        if item.when is not None and not item.when():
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
        "static_url": static_url,
        "footer": footer_context(request),
        "prompt_select_label": __import__("app.genai.prompts", fromlist=["select_label"]).select_label,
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
