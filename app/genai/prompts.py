"""Prompt registry (book §19, FR-20 versioning and history, FR-21 parameterisation)."""

from __future__ import annotations

import difflib
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

PROMPTS_DIR = Path(__file__).resolve().parents[2] / "prompts"
SEGMENTS = ("system", "compliance", "output")


@dataclass(frozen=True)
class PromptVersion:
    prompt_id: str
    version: str
    author: str
    reviewed_by: str
    reviewed_at: str
    change_note: str
    system: str
    compliance: str
    output: str
    parameters: dict[str, str]
    candidate: bool = False
    short_label: str = ""

    @property
    def label(self) -> str:
        return f"{self.prompt_id}-{self.version}"

    @property
    def shown(self) -> str:
        """Run-page / pinned label: 'BPC-SYS v2.8 (CAND)' when the version has a short label."""
        extra = f" ({self.short_label})" if self.short_label else ""
        return f"{self.prompt_id} v{self.version}{extra}"

    def render(self, segment: str) -> str:
        text = getattr(self, segment)
        for key, value in self.parameters.items():
            text = text.replace("{" + key + "}", value)
        return text.strip()

    def record(self) -> dict[str, Any]:
        return {
            "prompt_id": self.prompt_id,
            "version": self.version,
            "author": self.author,
            "reviewed_by": self.reviewed_by,
            "reviewed_at": self.reviewed_at,
            "parameters": dict(self.parameters),
            "candidate": self.candidate,
            "short_label": self.short_label,
            "shown": self.shown,
        }


@lru_cache
def _entry(prompt_id: str) -> dict[str, Any]:
    path = PROMPTS_DIR / f"{prompt_id.lower()}.yaml"
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def versions(prompt_id: str = "BPC-SYS") -> list[str]:
    return sorted(_entry(prompt_id)["versions"], key=lambda v: [int(p) for p in v.split(".")], reverse=True)


def current_version(prompt_id: str = "BPC-SYS") -> str:
    return str(_entry(prompt_id)["current"])


def get(prompt_id: str = "BPC-SYS", version: str | None = None) -> PromptVersion:
    entry = _entry(prompt_id)
    chosen = str(version or entry["current"])
    if chosen not in entry["versions"]:
        raise KeyError(f"{prompt_id} has no version {chosen}")
    data = entry["versions"][chosen]
    return PromptVersion(
        prompt_id=entry["prompt_id"],
        version=chosen,
        author=data.get("author", ""),
        reviewed_by=data.get("reviewed_by", ""),
        reviewed_at=str(data.get("reviewed_at", "")),
        change_note=data.get("change_note", ""),
        system=data["system"],
        compliance=data["compliance"],
        output=data["output"],
        parameters=dict(entry.get("parameters") or {}),
        candidate=bool(data.get("candidate")),
        short_label=str(data.get("label") or ""),
    )


def shown_version(version: str | None, prompt_id: str = "BPC-SYS") -> str:
    """Display string for a stored version id; unknown ids stay 'BPC-SYS v…'."""
    if not version:
        version = current_version(prompt_id)
    try:
        return get(prompt_id, str(version)).shown
    except KeyError:
        return f"{prompt_id} v{version}"


def select_label(version: str, prompt_id: str = "BPC-SYS") -> str:
    """Lab workspace select: candidate versions are named as such."""
    try:
        v = get(prompt_id, str(version))
    except KeyError:
        return f"{prompt_id} v{version}"
    if v.candidate and v.short_label:
        return f"{prompt_id} v{v.version} ({v.short_label} candidate)"
    return v.shown


def diff(prompt_id: str, old: str, new: str) -> dict[str, list[str]]:
    """Line diff per segment between two versions (FR-20: any past version diffable)."""
    a, b = get(prompt_id, old), get(prompt_id, new)
    out: dict[str, list[str]] = {}
    for segment in SEGMENTS:
        out[segment] = list(
            difflib.unified_diff(
                a.render(segment).splitlines(),
                b.render(segment).splitlines(),
                fromfile=f"{a.label} {segment}",
                tofile=f"{b.label} {segment}",
                lineterm="",
            )
        )
    return out
