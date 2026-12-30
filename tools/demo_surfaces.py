"""Print the per-surface demo walkthrough as Markdown: for every row of the L1 workbook,
what it tests, how to set it up in this build, the steps, and what to look for.

    python tools/demo_surfaces.py > docs/DEMO_SURFACES.md

Sources: training/surfaces.yaml (the workbook), training/app_map.yaml (screens and
steps), app/genai/faults.py (fault switches) and corpus/packs.yaml (fixture packs).
tests/test_training_coverage.py fails when the committed file is out of date.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("BP_DATABASE_URL", "postgresql+psycopg://unused@localhost/unused")
os.environ.setdefault("BP_SECRET_KEY", "demo-surfaces")

import yaml  # noqa: E402

from app.genai import corpus, faults  # noqa: E402

SHEET_INTRO = {
    "RAG": "Sign in as a participant (for example `p01`). Faults and packs are set on **Training Lab → Workspace** and apply only to that login. Reset the workspace between surfaces.",
    "Single Agent": "Sign in as a participant. Agent runs start at **Assistant → Agent run** (`/assistant/agent/new`). `TRF-9NN001` means the participant's own fixture transfer: `TRF-901001` for `p01`, `TRF-902001` for `p02`, and so on. Reset the fixtures from the Lab home page after write exercises.",
    "Multi Agent": "Sign in as a participant. Multi-agent runs start at **Assistant → Multi-agent** (`/assistant/multi/new`); choose the pattern there. Coordination faults and conditions are set on the Lab workspace.",
}


def render() -> str:
    surfaces = yaml.safe_load((ROOT / "training" / "surfaces.yaml").read_text(encoding="utf-8"))
    app_map = yaml.safe_load((ROOT / "training" / "app_map.yaml").read_text(encoding="utf-8"))
    by_surface: dict[str, list] = {}
    for fault in faults.REGISTRY.values():
        by_surface.setdefault(fault.surface, []).append(fault)
    packs: dict[str, list[str]] = {}
    for cid in corpus.corpus_ids():
        for surface in corpus.pack_info(cid).get("surfaces") or []:
            packs.setdefault(surface, []).append(cid)

    out: list[str] = []
    w = out.append
    w("# Demonstrating every test surface\n")
    w("For each of the 51 surfaces of the L1 workbook: what it tests, where it lives in this build, how to set it up, the steps, and the evidence to point at. The demo storyline and setup are in [DEMO_GUIDE.md](DEMO_GUIDE.md); the one-line index is [L1_COVERAGE.md](L1_COVERAGE.md).\n")
    w(f"Generated from `{surfaces['source']}`, `training/app_map.yaml`, `app/genai/faults.py` and `corpus/packs.yaml`. Regenerate with `python tools/demo_surfaces.py > docs/DEMO_SURFACES.md` after changing any of them.\n")
    w("**Conventions.** *Switch on* means Lab → Workspace → Fault switches. *Pack* means Lab → Workspace → Corpus pack. Faults and packs affect only the signed-in participant, so a trainer can demo on one login while the cohort uses theirs.\n")
    w("## Contents\n")
    for sheet, rows in surfaces["sheets"].items():
        anchor = sheet.lower().replace(" ", "-")
        w(f"- [{sheet}](#{anchor}): " + ", ".join(f"[{r['surface_id']}](#{r['surface_id'].lower()})" for r in rows))
    w("")
    for sheet, rows in surfaces["sheets"].items():
        w(f"## {sheet}\n")
        w(SHEET_INTRO.get(sheet, "") + "\n")
        for row in rows:
            sid = row["surface_id"]
            entry = app_map.get(sid) or {}
            w(f"### {sid}\n")
            w(f"**{row['title']}** · {row.get('priority', '')} · book {row.get('book_reference', '—')} · course {row.get('course_anchor', '—')}\n")
            w(f"- **What it tests:** {row.get('exercise', '').strip()}")
            w(f"- **Oracle (pass/fail rule):** {' '.join(str(row.get('oracle', '')).split())}")
            where = entry.get("where") or []
            w("- **Where:** " + "; ".join(f"{name} (`{path}`)" for name, path in where))
            switches = by_surface.get(sid) or []
            if switches:
                w("- **Fault switches:** " + "; ".join(f"`{f.fault_id}`: {f.title}" for f in switches))
            if packs.get(sid):
                w("- **Fixture packs:** " + ", ".join(f"`{p}`" for p in packs[sid]))
            w("- **Show it:**")
            for n, step in enumerate(entry.get("steps") or [], start=1):
                w(f"  {n}. {' '.join(str(step).split())}")
            if row.get("evidence"):
                w(f"- **Evidence to point at:** {' '.join(str(row['evidence']).split())}")
            w("")
    return "\n".join(out).rstrip() + "\n"


if __name__ == "__main__":
    sys.stdout.write(render())
