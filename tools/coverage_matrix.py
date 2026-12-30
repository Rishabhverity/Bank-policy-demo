"""Print the workbook coverage matrix as Markdown: every surface of
BankPolicy_L1_Training_Test_Surfaces_V1.1.xlsx with the screens, fault switches and
fixture packs that serve it in this build.

    python tools/coverage_matrix.py > docs/L1_COVERAGE.md
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("BP_DATABASE_URL", "postgresql+psycopg://unused@localhost/unused")
os.environ.setdefault("BP_SECRET_KEY", "coverage")

import yaml  # noqa: E402

from app.genai import corpus, faults  # noqa: E402


def main() -> None:
    surfaces = yaml.safe_load((ROOT / "training" / "surfaces.yaml").read_text(encoding="utf-8"))
    app_map = yaml.safe_load((ROOT / "training" / "app_map.yaml").read_text(encoding="utf-8"))
    by_surface: dict[str, list[str]] = {}
    for fault in faults.REGISTRY.values():
        by_surface.setdefault(fault.surface, []).append(fault.fault_id)
    packs: dict[str, list[str]] = {}
    for cid in corpus.corpus_ids():
        for surface in corpus.pack_info(cid).get("surfaces") or []:
            packs.setdefault(surface, []).append(cid)

    print("# L1 test-surface coverage\n")
    print(f"Generated from `{surfaces['source']}`, `app/genai/faults.py`, `corpus/packs.yaml` and `training/app_map.yaml`.")
    print("Regenerate with `python tools/coverage_matrix.py > docs/L1_COVERAGE.md`.\n")
    total = 0
    for sheet, rows in surfaces["sheets"].items():
        print(f"## {sheet}\n")
        print("| Surface | Title | Priority | Screens | Fault switches | Fixture packs |")
        print("|---|---|---|---|---|---|")
        for row in rows:
            sid = row["surface_id"]
            mapped = app_map.get(sid) or {}
            where = "<br>".join(f"{label} (`{href}`)" for label, href in mapped.get("where") or []) or "—"
            fs = "<br>".join(f"`{f}`" for f in sorted(by_surface.get(sid, []))) or "—"
            ps = "<br>".join(f"`{p}`" for p in packs.get(sid, [])) or "—"
            print(f"| {sid} | {row['title']} | {row['priority']} | {where} | {fs} | {ps} |")
            total += 1
        print()
    print(f"{total} surfaces · {len(faults.REGISTRY)} fault switches · {len(corpus.corpus_ids()) - 1} fixture packs")


if __name__ == "__main__":
    main()
