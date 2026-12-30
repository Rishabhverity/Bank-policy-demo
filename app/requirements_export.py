"""requirements.json (build spec 9.2): the published stories of section 7 with the
business rules and policies each criterion traces to, and from Phase B the book's FR
and NFR set with section-qualified ids. Sources: aut/stories.yaml and
aut/book_requirements.yaml, both committed data."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

AUT = Path(__file__).resolve().parent.parent / "aut"


def build() -> dict[str, Any]:
    stories = yaml.safe_load((AUT / "stories.yaml").read_text(encoding="utf-8"))
    book = yaml.safe_load((AUT / "book_requirements.yaml").read_text(encoding="utf-8"))
    rules = {r["id"]: r for r in stories["business_rules"]}
    for story in stories["stories"]:
        for criterion in story["criteria"]:
            unknown = set(criterion["rules"]) - set(rules)
            if unknown:
                raise ValueError(f"{criterion['id']} traces to unknown rules {sorted(unknown)}")
    return {
        "name": "bankpolicy-copilot",
        "modes": {
            "conventional": {"source": stories["source"], "stories": stories["stories"], "business_rules": stories["business_rules"]},
            "assistant": {
                "source": book["source"],
                "applies_to": ["rag", "agent", "multi_agent"],
                "requirements": book["requirements"],
            },
        },
        # Flat views for tools that only want ids.
        "story_ids": [s["id"] for s in stories["stories"]],
        "criterion_ids": [c["id"] for s in stories["stories"] for c in s["criteria"]],
        "book_requirement_ids": [r["qualified_id"] for r in book["requirements"]],
    }
