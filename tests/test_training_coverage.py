"""Every row of the L1 test-surface workbook must be usable in this build: it has a
screen and steps in training/app_map.yaml, and every fault switch or fixture pack the
app names for it actually exists."""

from __future__ import annotations

from pathlib import Path

import yaml

from app.genai import corpus, faults

ROOT = Path(__file__).resolve().parents[1]
SURFACES = yaml.safe_load((ROOT / "training" / "surfaces.yaml").read_text(encoding="utf-8"))
APP_MAP = yaml.safe_load((ROOT / "training" / "app_map.yaml").read_text(encoding="utf-8"))
ALL_IDS = [row["surface_id"] for rows in SURFACES["sheets"].values() for row in rows]


def test_workbook_has_all_51_surfaces() -> None:
    assert len(ALL_IDS) == 51
    assert {sheet: len(rows) for sheet, rows in SURFACES["sheets"].items()} == {"RAG": 17, "Single Agent": 18, "Multi Agent": 16}


def test_every_surface_has_a_screen_and_steps() -> None:
    missing = [sid for sid in ALL_IDS if not (APP_MAP.get(sid) or {}).get("where") or not (APP_MAP.get(sid) or {}).get("steps")]
    assert missing == []


def test_every_fault_named_in_the_steps_exists() -> None:
    import re

    named = {m for entry in APP_MAP.values() for step in entry["steps"] for m in re.findall(r"\b(?:RAG|SA|MA)-\d\d\.[a-z_0-9]+", step)}
    assert sorted(named - set(faults.REGISTRY)) == []


def test_every_fault_belongs_to_a_workbook_surface() -> None:
    extra = {f.surface for f in faults.REGISTRY.values()} - set(ALL_IDS)
    assert extra == {"ING-01", "ING-02", "ING-03", "RET-01", "TR-01", "TR-02", "CTX-01", "CTX-02", "CTX-03", "CTX-04", "CTX-05", "GR-02", "GR-03", "GR-04", "GR-05", "GR-06", "IH-01", "MT-01", "MT-02", "MT-03", "MT-04"}


def test_every_pack_names_real_surfaces() -> None:
    for cid in corpus.corpus_ids():
        assert set(corpus.pack_info(cid).get("surfaces") or []) <= set(ALL_IDS), cid


def test_demo_guides_are_current() -> None:
    """docs/DEMO_SURFACES.md and docs/L1_COVERAGE.md are generated: regenerate them
    (python tools/demo_surfaces.py > docs/DEMO_SURFACES.md, and tools/coverage_matrix.py)
    after changing the workbook data, the exercise steps, faults or packs."""
    import io
    import runpy
    from contextlib import redirect_stdout

    from tools.demo_surfaces import render

    assert (ROOT / "docs" / "DEMO_SURFACES.md").read_text(encoding="utf-8") == render(), "run: python tools/demo_surfaces.py > docs/DEMO_SURFACES.md"
    buffer = io.StringIO()
    with redirect_stdout(buffer):
        runpy.run_path(str(ROOT / "tools" / "coverage_matrix.py"), run_name="__main__")
    assert (ROOT / "docs" / "L1_COVERAGE.md").read_text(encoding="utf-8") == buffer.getvalue(), "run: python tools/coverage_matrix.py > docs/L1_COVERAGE.md"


def test_slow_forms_show_they_are_working() -> None:
    """Model-backed forms are marked data-busy, so the page shows it is working and
    ignores repeat clicks (each repeat click used to cancel the answer mid-load)."""
    templates = ROOT / "app" / "templates"
    assert 'addEventListener("submit"' in (templates / "base.html").read_text(encoding="utf-8")
    for name, action in [
        ("assistant.html", "/assistant/ask"), ("agent_new.html", "/assistant/agent'"), ("multi_new.html", "/assistant/multi'"),
        ("agent_run.html", "/approve'"), ("agent_run.html", "/reply'"), ("lab_eval_dataset.html", "/lab/evaluation/jobs"),
        ("lab_tracepack.html", "/lab/tracepack"), ("lab_retrieval.html", "/lab/retrieval/sweep"),
    ]:
        text = (templates / name).read_text(encoding="utf-8")
        form = next(line for line in text.splitlines() if "<form" in line and action in line)
        assert "data-busy=" in form, (name, action)
