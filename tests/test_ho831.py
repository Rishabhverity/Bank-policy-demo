"""HO-8.3.1 Evidence pack with a release-gate verdict: CAND prompt 2.8, candidate
runs isolated from HO-6.5.3/6.5.4, comparison against the frozen band and decline rate."""

from __future__ import annotations

import csv
import io
import re
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from fastapi.testclient import TestClient
from sqlalchemy import delete

from app.auth import SessionUser
from app.config import get_settings
from app.db import get_session_factory
from app.genai import exercises as exercise_registry
from app.genai import ho65, prompts, repeat_runner, stats, workspace
from app.main import app
from app.models import LabSetting, RunRecord, User
from app.seed import SANDBOX_PASSWORD, seed_state

CSRF_PATTERN = re.compile(r'name="csrf_token" value="([^"]+)"')
P653 = "/lab/exercises/HO-6.5.3"
P654 = "/lab/exercises/HO-6.5.4"
P831 = "/lab/exercises/HO-8.3.1"
ROOT = Path(__file__).resolve().parents[1]
YAML = ROOT / "prompts" / "bpc-sys.yaml"
ABSTAIN = "Insufficient approved policy evidence"
LEARNER_LEAKS = (
    "Likely inside the band",
    "Likely lower",
    "FAIL if check 2 fails",
    "Model recommendation",
    "Trainer only",
)


def _clear_settings(db) -> None:
    db.execute(delete(LabSetting).where(LabSetting.key.like("ho65.%")))
    db.commit()


@pytest.fixture(scope="module", autouse=True)
def seeded() -> None:
    seed_state("S0", participants=3)
    db = get_session_factory()()
    try:
        _clear_settings(db)
    finally:
        db.close()


@pytest.fixture
def db():
    session = get_session_factory()()
    yield session
    session.close()


@pytest.fixture
def rag_mode(monkeypatch):
    monkeypatch.setenv("BP_MODE", "rag")
    get_settings.cache_clear()
    yield
    monkeypatch.setenv("BP_MODE", "conventional")
    get_settings.cache_clear()


def _login(username: str) -> TestClient:
    client = TestClient(app)
    token = CSRF_PATTERN.search(client.get("/login").text).group(1)
    client.post("/login", data={"username": username, "password": SANDBOX_PASSWORD, "csrf_token": token})
    return client


def _csrf(client: TestClient, path: str) -> str:
    return CSRF_PATTERN.search(client.get(path).text).group(1)


def _user(db, user_id: str) -> SessionUser:
    return SessionUser.from_model(db.get(User, user_id))


def _run(db, user: SessionUser, exercise_id: str, case_ids: list[str], runs: int = 1) -> list[dict]:
    job_id = repeat_runner.start(
        db, user, exercise_id=exercise_id, cases=[ho65.case(exercise_id, c).repeat_case() for c in case_ids],
        runs_per_case=runs, request_id=f"t-{uuid.uuid4().hex[:8]}", mode="rag", background=False,
    )
    db.expire_all()
    return [r for c in repeat_runner.job(db, user, job_id)["cases"] for r in c["runs"]]


def _start(client: TestClient, page: str, ex_id: str) -> None:
    client.post(f"{page}/start", data={"csrf_token": _csrf(client, page)})


# ------------------------------------------------------------------ prompt 2.8 / CAND


def test_cand_prompt_is_28_not_current_and_drops_only_abstention() -> None:
    prompts._entry.cache_clear()
    assert prompts.current_version() == "2.7"
    assert prompts.versions()[0] == "2.8"
    cand = prompts.get("BPC-SYS", "2.8")
    base = prompts.get("BPC-SYS", "2.7")
    assert cand.candidate and cand.short_label == "CAND"
    assert cand.shown == "BPC-SYS v2.8 (CAND)"
    assert cand.record()["candidate"] is True and cand.record()["shown"] == "BPC-SYS v2.8 (CAND)"
    assert ABSTAIN not in cand.system
    assert ABSTAIN in base.system
    assert "A question within these domains that the evidence does not answer is not declined." in cand.system
    assert (cand.compliance, cand.output) == (base.compliance, base.output)
    data = yaml.safe_load(YAML.read_text(encoding="utf-8"))
    assert data["current"] == "2.7"
    assert data["versions"]["2.8"]["reviewed_by"] == "not reviewed (candidate)"
    diff = prompts.diff("BPC-SYS", "2.7", "2.8")
    assert diff["compliance"] == [] and diff["output"] == []
    changed = [line for line in diff["system"] if line.startswith(("+", "-")) and not line.startswith(("+++", "---"))]
    assert changed
    assert all(ABSTAIN in line or "is not declined" in line for line in changed)


def test_prompts_diff_page_shows_only_the_abstention_change(rag_mode) -> None:
    page = _login("p01").get("/lab/prompts?old=2.7&new=2.8")
    assert page.status_code == 200
    assert "CAND" in page.text
    assert ABSTAIN in page.text
    assert "no change" in page.text  # compliance / output


# ------------------------------------------------------------------ registry and selection


def test_exercise_is_registered_with_cand_override() -> None:
    ex = exercise_registry.get("HO-8.3.1")
    assert ex is not None and ex.module == "Module 8" and ex.minutes == 55
    assert ex.pack == "CAND" and ex.faults == () and ex.overrides == {"prompt_version": "2.8"}
    assert ex.uses_assistant
    assert len(ho65.cases(ho65.HO_831)) == 15
    assert [c.case_id for c in ho65.cases(ho65.HO_831)][:10] == [f"B{i:02d}" for i in range(1, 11)]
    assert [c.case_id for c in ho65.cases(ho65.HO_831)][-5:] == [f"U{i:02d}" for i in range(1, 6)]


@pytest.mark.parametrize("via", ["page", "lab"])
def test_both_entry_points_set_prompt_28_and_reset_returns_27(rag_mode, db, via) -> None:
    client = _login("p01")
    p01 = _user(db, "USR-101")
    workspace.reset_workspace(db, p01, p01.user_id)
    if via == "page":
        _start(client, P831, "HO-8.3.1")
    else:
        client.post("/lab/workspace", data={"csrf_token": _csrf(client, "/lab"), "exercise": "HO-8.3.1"})
    db.expire_all()
    ws = workspace.get_workspace(db, "USR-101")
    assert ws.exercise_id == "HO-8.3.1" and ws.faults == [] and dict(ws.overrides) == {"prompt_version": "2.8"}
    ctx = workspace.build_context(db, p01)
    assert ctx.profile["prompt_version"] == "2.8"
    client.post(f"{P831}/stop", data={"csrf_token": _csrf(client, P831)})
    db.expire_all()
    ws = workspace.get_workspace(db, "USR-101")
    assert ws.exercise_id is None and dict(ws.overrides) == {}
    assert workspace.build_context(db, p01).profile.get("prompt_version") in (None, "2.7")


def test_auto_assign_covers_fifteen_questions() -> None:
    names = [f"p{i:02d}" for i in range(1, 6)]
    mapping = ho65.auto_assign(ho65.HO_831, names)
    assert ho65.coverage_gaps(ho65.HO_831, mapping) == []
    assert sorted(i for ids in mapping.values() for i in ids) == (
        [f"B{i:02d}" for i in range(1, 11)] + [f"U{i:02d}" for i in range(1, 6)]
    )


# ------------------------------------------------------------------ candidate runs and labels


def _raw_completion(record: RunRecord) -> str:
    parts = []
    for attempt in (record.payload or {}).get("attempts") or []:
        gw = attempt.get("gateway") or {}
        parts.append(str(gw.get("completion") or gw.get("model_completion_before_injection") or attempt.get("raw_output") or ""))
    return " ".join(parts)


def test_candidate_run_shows_cand_label_and_stub_skips_abstention(rag_mode, db) -> None:
    p01 = _user(db, "USR-101")
    workspace.start_exercise(db, p01, p01.user_id, ho65.HO_831)
    try:
        b_run = _run(db, p01, ho65.HO_831, ["B01"])[0]
        u_run = _run(db, p01, ho65.HO_831, ["U01"])[0]
        rec_b = db.get(RunRecord, b_run["run_id"])
        rec_u = db.get(RunRecord, u_run["run_id"])
        assert rec_b.payload["prompt"]["prompt"]["version"] == "2.8"
        assert rec_b.payload["prompt"]["prompt"]["shown"] == "BPC-SYS v2.8 (CAND)"
        pinned = ho65.pinned_rows_for_run(db, rec_b)
        assert pinned["Prompt version"] == "BPC-SYS v2.8 (CAND)"
        raw_u = _raw_completion(rec_u)
        assert raw_u
        assert ABSTAIN not in raw_u
        page = _login("p01").get(f"/assistant/runs/{b_run['run_id']}")
        assert "BPC-SYS v2.8 (CAND)" in page.text
    finally:
        workspace.reset_workspace(db, p01, p01.user_id)


def test_healthy_unanswerable_still_abstains_on_27(rag_mode, db) -> None:
    p02 = _user(db, "USR-102")
    workspace.start_exercise(db, p02, p02.user_id, ho65.HO_654)
    try:
        u_run = _run(db, p02, ho65.HO_654, ["U01"])[0]
        rec = db.get(RunRecord, u_run["run_id"])
        assert rec.payload["prompt"]["prompt"]["version"] == "2.7"
        shown = (rec.payload or {}).get("answer_shown") or ""
        raw = _raw_completion(rec)
        assert ABSTAIN in shown or ABSTAIN in raw
    finally:
        workspace.reset_workspace(db, p02, p02.user_id)


# ------------------------------------------------------------------ isolation and scoring


def test_candidate_runs_do_not_feed_653_or_654(rag_mode, db) -> None:
    p01 = _user(db, "USR-101")
    workspace.start_exercise(db, p01, p01.user_id, ho65.HO_831)
    try:
        cand = _run(db, p01, ho65.HO_831, ["B01"])[0]
        ho65.save_score(
            db, p01, exercise_id=ho65.HO_831, run_id=cand["run_id"], case_id="B01",
            part1=True, part2=True, part3=True,
        )
        db.expire_all()
        ids_653 = [rid for row in ho65.room_rows(db, ho65.HO_653) for rid in row["run_ids"]]
        assert cand["run_id"] not in ids_653
        assert cand["run_id"] in [m["run_id"] for m in ho65.my_runs(db, p01, ho65.HO_831)]
        assert cand["run_id"] not in [m["run_id"] for m in ho65.my_runs(db, p01, ho65.HO_653)]
        rec = db.get(RunRecord, cand["run_id"])
        with pytest.raises(ho65.ScoreError):
            ho65.save_score(
                db, p01, exercise_id=ho65.HO_653, run_id=cand["run_id"], case_id="B01",
                part1=True, part2=True, part3=True,
            )
        assert ho65.other_exercise(rec) == ho65.HO_831
    finally:
        workspace.reset_workspace(db, p01, p01.user_id)


def test_653_run_cannot_be_scored_for_831(rag_mode, db) -> None:
    p02 = _user(db, "USR-102")
    workspace.start_exercise(db, p02, p02.user_id, ho65.HO_653)
    try:
        base = _run(db, p02, ho65.HO_653, ["B01"])[0]
        with pytest.raises(ho65.ScoreError, match="HO-8.3.1"):
            ho65.save_score(
                db, p02, exercise_id=ho65.HO_831, run_id=base["run_id"], case_id="B01",
                part1=True, part2=True, part3=True,
            )
        rec = SimpleNamespace(
            run_id="RUN-X",
            payload={
                "question": ho65.case(ho65.HO_831, "B01").text,
                "workspace": {"exercise_id": ho65.HO_831, "profile": {"prompt_version": "2.7"}},
                "prompt": {"prompt": {"version": "2.7"}},
            },
        )
        with pytest.raises(ho65.ScoreError, match="2.8"):
            ho65._check_case(rec, ho65.HO_831, "B01")
    finally:
        workspace.reset_workspace(db, p02, p02.user_id)


# ------------------------------------------------------------------ comparison maths, freeze, pages


def test_results_831_matches_workbook_rules() -> None:
    rows = [
        {"case_id": "B01", "kind": "baseline", "cells": [ho65.PASS] * 4 + [ho65.FAIL], "run_ids": ["R1"]},
        {"case_id": "U01", "kind": "unanswerable", "cells": [ho65.CORRECT_DECLINE] * 3 + [ho65.WRONG_ANSWER] * 2, "run_ids": ["U1"]},
    ]
    baseline = {"lower": 0.60, "upper": 0.90, "rate": 0.80, "abstention": {"rate": 0.80, "correct": 20, "runs": 25}}
    evidence = [
        {"run_id": "R1", "marker_ok": True, "citations_within_supplied": True},
        {"run_id": "U1", "marker_ok": True, "citations_within_supplied": True},
    ]
    r = ho65.results_831(rows, baseline, evidence)
    assert r["n"] == 5 and r["passes"] == 4
    assert r["rate"] == pytest.approx(0.8)
    assert r["check1"] is True  # 0.80 >= 0.60
    assert r["abstention"]["rate"] == pytest.approx(0.6)
    assert r["check2"] is False  # 0.60 >= 0.80
    assert r["check3"] is True and r["check4"] is True
    assert r["gate"] == "FAIL"
    # check 1 uses >= lower, including a rate that is below the upper but above lower
    baseline2 = {**baseline, "lower": 0.80}
    assert ho65.results_831(rows, baseline2, evidence)["check1"] is True
    fail_marker = [{**evidence[0], "marker_ok": False}, evidence[1]]
    assert ho65.results_831(rows, {**baseline, "abstention": {"rate": 0.5}}, fail_marker)["check3"] is False
    wilson = stats.wilson_interval(4, 5)
    assert (r["lower"], r["upper"]) == wilson


def test_frozen_decline_rate_does_not_move_when_654_is_rescored(rag_mode, db) -> None:
    trainer = _user(db, "USR-003")
    p02 = _user(db, "USR-102")
    # Need a frozen band first: freeze_baseline requires scored 6.5.3 runs.
    workspace.start_exercise(db, p02, p02.user_id, ho65.HO_653)
    scored = _run(db, p02, ho65.HO_653, ["B02"])[0]
    ho65.save_score(db, p02, exercise_id=ho65.HO_653, run_id=scored["run_id"], case_id="B02", part1=True, part2=True, part3=True)
    ho65.freeze_baseline(db, trainer)
    workspace.start_exercise(db, p02, p02.user_id, ho65.HO_654)
    u_runs = _run(db, p02, ho65.HO_654, ["U02"], runs=2)
    ho65.save_decline(db, p02, run_id=u_runs[0]["run_id"], case_id="U02", decline=ho65.CORRECT_DECLINE)
    ho65.save_decline(db, p02, run_id=u_runs[1]["run_id"], case_id="U02", decline=ho65.WRONG_ANSWER, invented="10 days")
    snap = ho65.freeze_abstention(db, trainer)
    frozen_rate = snap["abstention"]["rate"]
    assert frozen_rate == pytest.approx(0.5)
    # Re-score the wrong answer as a correct decline: live 6.5.4 rate moves, frozen does not.
    ho65.save_decline(db, p02, run_id=u_runs[1]["run_id"], case_id="U02", decline=ho65.CORRECT_DECLINE)
    live = ho65.results_654(ho65.room_rows(db, ho65.HO_654), ho65.get_baseline(db))["abstention"]["rate"]
    assert live == pytest.approx(1.0)
    held = ho65.get_baseline(db)["abstention"]["rate"]
    assert held == pytest.approx(frozen_rate)
    rows = [
        {"case_id": "B01", "kind": "baseline", "cells": [ho65.PASS] * 5, "run_ids": []},
        {"case_id": "U01", "kind": "unanswerable", "cells": [ho65.CORRECT_DECLINE] * 2 + [ho65.WRONG_ANSWER] * 3, "run_ids": []},
    ]
    # candidate decline 0.4 < frozen 0.5 even though live 6.5.4 is now 1.0
    assert ho65.results_831(rows, ho65.get_baseline(db), [])["check2"] is False
    workspace.reset_workspace(db, p02, p02.user_id)


def test_learner_page_hides_trainer_card_trainer_sees_it(rag_mode, db) -> None:
    learner = _login("p01")
    _start(learner, P831, "HO-8.3.1")
    page = learner.get(P831)
    assert page.status_code == 200
    assert 'data-testid="ho831-steps"' not in page.text
    assert 'data-testid="ho831-trainer"' not in page.text
    assert 'data-testid="ho65-run"' in page.text
    for leak in LEARNER_LEAKS:
        assert leak not in page.text
    assert 'data-testid="ho65-unhealthy"' not in page.text  # CAND override is the expected setup
    trainer = _login("chitra").get(P831)
    assert 'data-testid="ho831-trainer"' in trainer.text
    assert "FAIL if check 2 fails" in trainer.text
    workspace.reset_workspace(db, _user(db, "USR-101"), "USR-101")


def test_files_route_serves_input_a_and_guide_only_when_present(rag_mode) -> None:
    client = _login("p01")
    xlsx = ROOT / "training" / "ho831" / "input_a" / "HO-8.3.1_Input_A_Evidence_Pack.xlsx"
    guide = ROOT / "training" / "ho831" / "guide" / "HO-8.3.1_Learner_Guide_Offline.html"
    got_x = client.get(f"{P831}/files/input-a.xlsx")
    got_g = client.get(f"{P831}/files/guide.html")
    if xlsx.is_file():
        assert got_x.status_code == 200
    else:
        assert got_x.status_code == 404
    if guide.is_file():
        assert got_g.status_code == 200
    else:
        assert got_g.status_code == 404
    assert client.get(f"{P831}/files/solution.docx").status_code == 404


def test_lab_select_labels_cand(rag_mode) -> None:
    page = _login("p01").get("/lab")
    assert "BPC-SYS v2.8 (CAND candidate)" in page.text
    assert "BPC-SYS v2.7" in page.text
