"""Training-defect switchboard (FR-31 skeleton).

Defects are enabled with BP_DEFECTS (comma-separated ids). Exam defects are never
registered here. Each active id is recorded on /version and in capabilities.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.config import get_settings

# Global business-rule defects. Ids are named after the rule they break; SD-xx is
# reserved for the book V1.3 §32 catalogue. Surface faults live in app.genai.faults.
BR04_WINDOW_60_DAYS = "BR-04.window_60_days"
BR07_THRESHOLD_5000 = "BR-07.threshold_5000"


@dataclass(frozen=True)
class DefectSpec:
    defect_id: str
    title: str
    summary: str


REGISTRY: dict[str, DefectSpec] = {
    BR04_WINDOW_60_DAYS: DefectSpec(
        BR04_WINDOW_60_DAYS,
        "Wrong recovery window",
        "BR-04 compares settlements against 60 days instead of 90.",
    ),
    BR07_THRESHOLD_5000: DefectSpec(
        BR07_THRESHOLD_5000,
        "Low approval threshold",
        "BR-07 treats 5,000 EUR as the team-lead approval threshold instead of 10,000.",
    ),
}


def known_defect_ids() -> list[str]:
    return sorted(REGISTRY)


def is_active(defect_id: str) -> bool:
    return defect_id in get_settings().active_defects


def active_defects() -> list[str]:
    """Active ids that are registered; unknown ids in BP_DEFECTS are ignored quietly."""
    return [d for d in get_settings().active_defects if d in REGISTRY]


def capabilities_payload() -> dict:
    return {
        "known": [
            {"id": spec.defect_id, "title": spec.title, "summary": spec.summary}
            for spec in REGISTRY.values()
        ],
        "active": active_defects(),
    }
