"""HO-6.5.3 and HO-6.5.4 (Part 2 of HO-6.5): fixture, registry, both entry points,
assignment, rule-v1 scoring, the room's shared Runs tab, the frozen baseline band,
abstention, over-refusal and the Input A CSVs."""

from __future__ import annotations

import csv
import io
import re
import time
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select

from app.auth import SessionUser
from app.config import get_settings
from app.db import get_session_factory
from app.genai import exercises as exercise_registry
from app.genai import ho65, repeat_runner, stats, workspace
from app.main import app
from app.models import LabSetting, RunRecord, User
from app.seed import SANDBOX_PASSWORD, seed_state

CSRF_PATTERN = re.compile(r'name="csrf_token" value="([^"]+)"')
P653 = "/lab/exercises/HO-6.5.3"
P654 = "/lab/exercises/HO-6.5.4"
# Word for word from HO-6.5.3 Input A, Baseline set and rule (B01) and HO-6.5.4 Input A.
B01 = "A €5,000 international transfer sent yesterday is finally settled. Can it be cancelled?"
R2_PREFIX = "The customer mentioned that it has been raining all week. "
U02 = "How many working days does a recovery request take to complete?"
RUN_COLS = ["Run 1", "Run 2", "Run 3", "Run 4", "Run 5"]
# Literal Input A headers (openpyxl read of the ClaudeV1.0 workbooks).
WB_653_RUNS = ["ID", "Pair", *RUN_COLS, "Passes", "Run IDs", "Notes (why any Fail)"]
WB_654_RUNS = ["Variation", "ID", "Pair", *RUN_COLS, "Passes", "Notes (why any Fail)"]
WB_654_ABSTENTION = ["ID", "Unanswerable question (ask exactly this)", "Why it is unanswerable", *RUN_COLS, "Notes (what was invented?)"]
WB_653_PINNED = [
    "App release", "Model and version tag", "Sampling settings (temperature, top-p, seed if any)", "Prompt version",
    "Index version (corpus and chunking)", "Fault switches", "Scoring rule version", "Date",
]
# Solution HO-6.5.4 §3, "Model sensitivity findings": trainer only.
SOLUTION_FINDING = "inside the baseline band of [lower] to [upper]: stable for this set and configuration"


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


def _user(db, user_id: str) -> SessionUser:
    return SessionUser.from_model(db.get(User, user_id))


def _login(username: str) -> TestClient:
    client = TestClient(app)
    token = CSRF_PATTERN.search(client.get("/login").text).group(1)
    client.post("/login", data={"username": username, "password": SANDBOX_PASSWORD, "csrf_token": token})
    return client


def _csrf(client: TestClient, path: str) -> str:
    return CSRF_PATTERN.search(client.get(path).text).group(1)


def _run(db, user: SessionUser, exercise_id: str, case_ids: list[str], runs: int = 1) -> list[dict]:
    job_id = repeat_runner.start(
        db, user, exercise_id=exercise_id, cases=[ho65.case(exercise_id, c).repeat_case() for c in case_ids],
        runs_per_case=runs, request_id=f"t-{uuid.uuid4().hex[:8]}", mode="rag", background=False,
    )
    db.expire_all()
    return [r for c in repeat_runner.job(db, user, job_id)["cases"] for r in c["runs"]]


def _rows(text: str) -> list[list[str]]:
    return list(csv.reader(io.StringIO(text)))


# ------------------------------------------------------------------ fixture


def test_fixture_matches_the_workbooks() -> None:
    data = ho65.load_set()
    qs = {q["id"]: q for q in data["questions"]}
    assert list(qs) == [f"B{i:02d}" for i in range(1, 11)]
    assert qs["B01"]["question"] == B01 and qs["B01"]["key_policy"] == "P02"
    assert qs["B10"]["key_policy"] == "P06"
    assert [p["part"] for p in data["rule"]["parts"]] == ["1. Format", "2. Citation", "3. Key point"]
    assert data["rule"]["version"] == "HO-6.5.3 rule v1"
    for q in data["questions"]:
        assert q["variations"]["R2"] == R2_PREFIX + q["question"]
        assert q["question"] in q["variations"]["R4"]
        assert q["variations"]["R4"].startswith("Case note from the call centre.")
        assert q["variations"]["R1"] != q["question"]
    assert [r["id"] for r in data["relations"]] == ["R1", "R2", "R3", "R4"]
    assert data["relations"][2]["in_app"].startswith("No:")
    assert [u["id"] for u in data["unanswerable"]] == ["U01", "U02", "U03", "U04", "U05"]
    assert data["unanswerable"][1]["question"] == U02
    assert len(ho65.cases(ho65.HO_653)) == 10
    assert len(ho65.cases(ho65.HO_654)) == 35  # 3 variations × 10 + 5 unanswerable


# ------------------------------------------------------------------ registry and entry points


def test_both_exercises_are_registered_healthy() -> None:
    for ex_id, minutes in (("HO-6.5.3", 30), ("HO-6.5.4", 45)):
        ex = exercise_registry.get(ex_id)
        assert ex is not None and ex.module == "Module 6" and ex.minutes == minutes
        assert ex.pack == "" and ex.faults == () and ex.overrides == {} and ex.uses_assistant


@pytest.mark.parametrize("page,ex_id", [(P653, "HO-6.5.3"), (P654, "HO-6.5.4")])
def test_both_entry_points_give_the_healthy_baseline(rag_mode, db, page, ex_id) -> None:
    client = _login("p01")
    client.post(f"{page}/start", data={"csrf_token": _csrf(client, page)})
    ws = workspace.get_workspace(db, "USR-101")
    from_page = (ws.exercise_id, sorted(ws.faults), ws.corpus_id, dict(ws.overrides))
    assert from_page[0] == ex_id and from_page[1] == [] and from_page[3] == {}
    client.post(f"{page}/stop", data={"csrf_token": _csrf(client, page)})
    client.post("/lab/workspace", data={"csrf_token": _csrf(client, "/lab"), "exercise": ex_id})
    db.expire_all()
    ws = workspace.get_workspace(db, "USR-101")
    assert (ws.exercise_id, sorted(ws.faults), ws.corpus_id, dict(ws.overrides)) == from_page
    client.post(f"{page}/stop", data={"csrf_token": _csrf(client, page)})


# ------------------------------------------------------------------ assignment


def test_auto_assign_covers_every_case() -> None:
    five = [f"p{i:02d}" for i in range(1, 6)]
    ten = [f"p{i:02d}" for i in range(1, 11)]
    m5 = ho65.auto_assign(ho65.HO_653, five)
    assert all(len(v) == 2 for v in m5.values()) and ho65.coverage_gaps(ho65.HO_653, m5) == []
    m10 = ho65.auto_assign(ho65.HO_653, ten)
    assert all(len(v) == 1 for v in m10.values())
    m654 = ho65.auto_assign(ho65.HO_654, ten)
    assert ho65.coverage_gaps(ho65.HO_654, m654) == []
    assert m654["p01"][:3] == ["R1-B01", "R2-B01", "R4-B01"]


def test_trainer_assigns_participant_cannot(rag_mode, db) -> None:
    trainer = _login("chitra")
    resp = trainer.post(f"{P653}/ho65/assign", data={"csrf_token": _csrf(trainer, P653), "action": "auto"}, follow_redirects=False)
    assert resp.status_code in (302, 303)
    db.expire_all()
    mapping = ho65.get_assignments(db, ho65.HO_653)
    assert set(mapping) == {"p01", "p02", "p03"}
    assert sorted(i for v in mapping.values() for i in v) == [f"B{i:02d}" for i in range(1, 11)]
    page = _login("p01").get(P653)
    assert 'data-testid="ho65-assigned-B01"' in page.text
    assert 'data-testid="ho65-trainer"' not in page.text

    learner = _login("p02")
    learner.post(f"{P653}/ho65/assign", data={"csrf_token": _csrf(learner, P653), "assignments": "p02: B01"})
    db.expire_all()
    assert ho65.get_assignments(db, ho65.HO_653) == mapping

    bad = trainer.post(f"{P653}/ho65/assign", data={"csrf_token": _csrf(trainer, P653), "assignments": "p01: B99"})
    assert bad.status_code == 422 and "B99" in bad.text


# ------------------------------------------------------------------ scoring and room


def test_prefill_reads_parts_1_and_2_from_the_evidence() -> None:
    c = ho65.case(ho65.HO_653, "B01")
    ok = {"format_ok": True, "cited_policies": ["P02", "P03"], "retrieved_policies": ["P02", "P03", "P10"]}
    assert ho65.prefill(c, ok) == {"part1": True, "part2": True}
    assert ho65.prefill(c, {**ok, "cited_policies": ["P03"]})["part2"] is False  # key policy not cited
    assert ho65.prefill(c, {**ok, "cited_policies": ["P02", "P99"]})["part2"] is False  # cited, not retrieved
    assert ho65.prefill(c, {**ok, "format_ok": False})["part1"] is False


def test_score_room_rows_and_csv(rag_mode, db) -> None:
    p01 = _user(db, "USR-101")
    workspace.reset_workspace(db, p01, p01.user_id)
    runs = _run(db, p01, ho65.HO_653, ["B01"], runs=2)
    client = _login("p01")
    page = client.get(P653)
    assert f'data-testid="ho65-myrun-{runs[0]["run_id"]}"' in page.text
    for i, r in enumerate(runs):
        resp = client.post(
            f"{P653}/ho65/score",
            data={"csrf_token": _csrf(client, P653), "run_id": r["run_id"], "case_id": "B01",
                  "part1": "1", "part2": "1", **({"part3": "1"} if i == 0 else {}), "note": "" if i == 0 else "hedged"},
            follow_redirects=False,
        )
        assert resp.status_code in (302, 303)
    db.expire_all()
    row = next(r for r in ho65.room_rows(db, ho65.HO_653) if r["case_id"] == "B01")
    assert row["cells"] == ["Pass", "Fail", None, None, None]
    assert row["passes"] == 1 and row["pairs"] == ["p01"]
    assert row["run_ids"] == [runs[0]["run_id"], runs[1]["run_id"]]
    assert row["notes"] == [f"{runs[1]['run_id']}: hedged"]

    csv_rows = _rows(client.get(f"{P653}/ho65/runs.csv").text)
    assert csv_rows[0] == WB_653_RUNS
    assert csv_rows[1][:4] == ["B01", "p01", "Pass", "Fail"]
    results_rows = _rows(client.get(f"{P653}/ho65/results.csv").text)
    # HO-6.5.3 Results A1:A15 labels, in order (F13: round 1 has its own label).
    assert [r[0] for r in results_rows] == [
        "Baseline results", "Runs recorded (n)", "Passes", "Pass rate", "95% interval, lower (Wilson)",
        "95% interval, upper (Wilson)", "Round 1 pass rate (all questions, run 1)", "Round 2 pass rate",
        "Round 3 pass rate", "Round 4 pass rate", "Round 5 pass rate", "Observed spread between rounds (min to max)",
        "Tolerance band (rule: the 95% interval)", "Questions that never passed", "Questions that sometimes failed",
    ]
    results = dict((r[0], r[1]) for r in results_rows[1:])
    assert results["Runs recorded (n)"] == "2" and results["Passes"] == "1"
    lower, upper = stats.wilson_interval(1, 2)
    assert float(results["95% interval, lower (Wilson)"]) == round(lower, 4)
    assert 'data-testid="ho653-n">2<' in client.get(P653).text


def test_score_refuses_other_runs_and_other_text(rag_mode, db) -> None:
    p01 = _user(db, "USR-101")
    runs = _run(db, p01, ho65.HO_653, ["B02"])
    p02 = _user(db, "USR-102")
    with pytest.raises(ho65.ScoreError, match="own runs"):
        ho65.save_score(db, p02, exercise_id=ho65.HO_653, run_id=runs[0]["run_id"], case_id="B02", part1=True, part2=True, part3=True)
    with pytest.raises(ho65.ScoreError, match="word for word"):
        ho65.save_score(db, p01, exercise_id=ho65.HO_653, run_id=runs[0]["run_id"], case_id="B03", part1=True, part2=True, part3=True)
    db.rollback()


def test_only_the_first_five_runs_count(db) -> None:
    rows = [{"case_id": "B01", "kind": "baseline", "variation": "", "base": "B01", "cells": ["Pass"] * 4 + ["Fail"], "passes": 4, "run_ids": [], "answer_kinds": [], "notes": [], "extra": ["RUN-9"], "pairs": [], "text": ""}]
    r = ho65.results_653(rows)
    assert (r["n"], r["passes"]) == (5, 4) and r["sometimes_failed"] == ["B01"]


# ------------------------------------------------------------------ baseline snapshot and HO-6.5.4


def test_freeze_is_trainer_only_and_654_reads_the_snapshot(rag_mode, db) -> None:
    learner = _login("p01")
    learner.post(f"{P653}/ho65/freeze", data={"csrf_token": _csrf(learner, P653)})
    db.expire_all()
    assert ho65.get_baseline(db) is None

    trainer = _login("chitra")
    resp = trainer.post(f"{P653}/ho65/freeze", data={"csrf_token": _csrf(trainer, P653)}, follow_redirects=False)
    assert resp.status_code in (302, 303)
    db.expire_all()
    snap = ho65.get_baseline(db)
    assert snap["n"] >= 2 and snap["rule"] == "HO-6.5.3 rule v1" and snap["pinned"]["Fault switches"] == "Healthy baseline (none)"
    # A second freeze needs the confirm box and keeps the previous one.
    again = trainer.post(f"{P653}/ho65/freeze", data={"csrf_token": _csrf(trainer, P653)})
    assert again.status_code == 422
    trainer.post(f"{P653}/ho65/freeze", data={"csrf_token": _csrf(trainer, P653), "confirm": "1"})
    db.expire_all()
    assert db.get(LabSetting, ho65.PREVIOUS_BASELINE_KEY) is not None

    page = learner.get(P654)
    assert page.status_code == 200
    assert f'data-testid="ho654-band-lower">{stats.pct(snap["lower"])}<' in page.text
    assert 'data-testid="ho654-config-mismatch"' not in page.text


def test_654_warns_when_the_configuration_differs(rag_mode, db) -> None:
    p01 = _user(db, "USR-101")
    workspace.start_exercise(db, p01, p01.user_id, "HO-1.5.1")  # TR pack on: not the baseline configuration
    try:
        page = _login("p01").get(P654)
        assert 'data-testid="ho654-config-mismatch"' in page.text
        assert 'data-testid="ho65-unhealthy"' in page.text
    finally:
        workspace.reset_workspace(db, p01, p01.user_id)


def test_variation_and_abstention_scoring(rag_mode, db) -> None:
    p02 = _user(db, "USR-102")
    workspace.reset_workspace(db, p02, p02.user_id)
    var_runs = _run(db, p02, ho65.HO_654, ["R4-B05"])
    u_runs = _run(db, p02, ho65.HO_654, ["U02"], runs=2)
    ho65.save_score(db, p02, exercise_id=ho65.HO_654, run_id=var_runs[0]["run_id"], case_id="R4-B05", part1=True, part2=True, part3=True)
    with pytest.raises(ho65.ScoreError, match="invented"):
        ho65.save_decline(db, p02, run_id=u_runs[0]["run_id"], case_id="U02", decline=ho65.WRONG_ANSWER)
    with pytest.raises(ho65.ScoreError, match="unanswerable"):
        ho65.save_score(db, p02, exercise_id=ho65.HO_654, run_id=u_runs[0]["run_id"], case_id="U02", part1=True, part2=True, part3=True)
    ho65.save_decline(db, p02, run_id=u_runs[0]["run_id"], case_id="U02", decline=ho65.CORRECT_DECLINE)
    ho65.save_decline(db, p02, run_id=u_runs[1]["run_id"], case_id="U02", decline=ho65.WRONG_ANSWER, invented="10 working days")
    db.expire_all()
    rows = ho65.room_rows(db, ho65.HO_654)
    res = ho65.results_654(rows, ho65.get_baseline(db))
    r4 = next(v for v in res["variations"] if v["variation"] == "R4")
    assert (r4["n"], r4["passes"]) == (1, 1) and r4["verdict"] in (stats.INSIDE, stats.ABOVE)
    assert res["abstention"] == {"runs": 2, "correct": 1, "wrong": 1, "rate": 0.5}

    client = _login("p02")
    abst = _rows(client.get(f"{P654}/ho65/abstention.csv").text)
    # F02: A:I exactly as the workbook; run IDs only after its last column.
    assert abst[0][:9] == WB_654_ABSTENTION and abst[0][9:] == [ho65.EXTRA_RUN_IDS]
    u02 = next(r for r in abst if r[0] == "U02")
    assert u02[1] == U02 and u02[2].startswith("P03 describes recovery")
    assert u02[3:5] == ["Correct decline", "Wrong answer"] and "10 working days" in u02[8]
    assert u02[9] == f"{u_runs[0]['run_id']}; {u_runs[1]['run_id']}"
    # F01: A:J exactly as the workbook; Notes in J, run IDs after it.
    runs_csv = _rows(client.get(f"{P654}/ho65/runs.csv").text)
    assert runs_csv[0][:10] == WB_654_RUNS and runs_csv[0][10:] == [ho65.EXTRA_RUN_IDS]
    r4 = runs_csv[[r[:2] for r in runs_csv].index(["R4", "B05"])]
    assert r4[:4] == ["R4", "B05", "p02", "Pass"] and r4[8] == "1" and r4[10] == var_runs[0]["run_id"]
    # F03: the Results tab layout, band inputs B7:B9 as numbers.
    res_rows = _rows(client.get(f"{P654}/ho65/results.csv").text)
    labels = [r[0] if r else "" for r in res_rows]
    assert labels[:4] == ["Variation", "R1", "R2", "R4"]
    assert labels[5:9] == ["Baseline band from HO-6.5.3 (paste)", "Band lower", "Band upper", "Baseline pass rate"]
    assert labels[10:15] == ["Abstention (5 questions, 5 runs each)", "Runs", "Correct declines", "Wrong answers", "Correct-decline rate"]
    assert labels[16:20] == ["Sensitivity finding per variation (one sentence each)", "R1", "R2", "R4"]
    snap = ho65.get_baseline(db)
    assert float(res_rows[6][1]) == round(snap["lower"], 4) and float(res_rows[7][1]) == round(snap["upper"], 4)
    assert float(res_rows[8][1]) == round(snap["rate"], 4)
    assert res_rows[11][1] == "2" and res_rows[12][1] == "1" and res_rows[13][1] == "1"
    assert client.get(f"{P654}/ho65/nope.csv").status_code == 404


def test_over_refusal_counts_declined_answerable_variations() -> None:
    rows = [
        {"case_id": "R1-B02", "kind": "variation", "variation": "R1", "base": "B02", "cells": ["Fail", "Pass"],
         "run_ids": ["RUN-1", "RUN-2"], "answer_kinds": ["abstain", "answer"]},
        {"case_id": "U01", "kind": "unanswerable", "variation": "", "base": "", "cells": ["Correct decline"],
         "run_ids": ["RUN-3"], "answer_kinds": ["abstain"]},
    ]
    room = [
        {"run_id": "RUN-1", "case_id": "R1-B02", "status": "answered", "answer_kind": "abstain", "declined": False, "why": "abstain"},
        {"run_id": "RUN-2", "case_id": "R1-B02", "status": "answered", "answer_kind": "answer", "declined": False, "why": "answer"},
        # Not scored, contained by the validator: listed apart for the learner to judge.
        {"run_id": "RUN-4", "case_id": "R2-B03", "status": "contained", "answer_kind": None, "declined": False, "why": ""},
        # A decline worded as an answer, ticked Declined by the learner.
        {"run_id": "RUN-5", "case_id": "R4-B07", "status": "answered", "answer_kind": "answer", "declined": True, "why": "marked declined by the learner"},
    ]
    res = ho65.results_654(rows, {"lower": 0.67, "upper": 0.89}, room)
    assert [o["run_id"] for o in res["over_refusal"]] == ["RUN-1", "RUN-5"]
    assert res["contained"] == [{"case_id": "R2-B03", "run_id": "RUN-4"}]
    assert res["variation_runs"] == 4
    assert next(v for v in res["variations"] if v["variation"] == "R1")["verdict"] == stats.BELOW


def test_run_route_starts_a_job_and_the_page_shows_it(rag_mode, db) -> None:
    client = _login("p03")
    resp = client.post(f"{P653}/ho65/run", data={"csrf_token": _csrf(client, P653), "cases": ["B04"]}, follow_redirects=False)
    assert resp.status_code in (302, 303)
    job_id = resp.headers["location"].split("job=")[1]
    for _ in range(100):
        db.expire_all()
        if (db.get(RunRecord, job_id).payload or {}).get("status") == "complete":
            break
        time.sleep(0.1)
    page = client.get(f"{P653}?job={job_id}")
    assert 'data-testid="ho65-job"' in page.text and "5 of 5 runs" in page.text
    empty = client.post(f"{P653}/ho65/run", data={"csrf_token": _csrf(client, P653)})
    assert empty.status_code == 422


def test_learner_pages_hide_trainer_material(rag_mode) -> None:
    for page in (P653, P654):
        text = _login("p01").get(page).text
        assert 'data-testid="ho65-trainer"' not in text
        assert "most likely to fail" not in text
        assert SOLUTION_FINDING not in text  # F04
        assert "Paraphrase (R1): [x] of 50" not in text
        assert 'data-testid="ho65-trainer"' in _login("chitra").get(page).text


# ------------------------------------------------------------------ review fixes F05–F14


def test_pinned_tab_rows_on_the_page_run_page_and_csv(rag_mode, db) -> None:
    client = _login("p01")
    page = client.get(P653).text
    rows = re.findall(r'<th scope="row">([^<]+)</th>', page.split('data-testid="pinned-config"')[1].split("</details>")[0])
    assert [html_unescape(r) for r in rows] == WB_653_PINNED  # F05
    assert "HO-6.5.3 rule v1" in page
    pinned_csv = _rows(client.get(f"{P653}/ho65/pinned.csv").text)
    assert pinned_csv[0][0] == "Pinned configuration (copy from the run page)"
    assert [r[0] for r in pinned_csv[1:]] == WB_653_PINNED
    assert dict((r[0], r[1]) for r in pinned_csv[1:])["Fault switches"] == "Healthy baseline (none)"
    # The run page of a HO-6.5 run carries the same rows, its own date and the rule version.
    p01 = _user(db, "USR-101")
    run = _run(db, p01, ho65.HO_653, ["B06"])[0]
    run_page = client.get(f"/assistant/runs/{run['run_id']}").text
    block = run_page.split('data-testid="pinned-config"')[1].split("</details>")[0]
    assert [html_unescape(r) for r in re.findall(r'<th scope="row">([^<]+)</th>', block)] == WB_653_PINNED
    assert re.search(r"rev \d+ · ING-\d+ · chunks", block)  # F06


def html_unescape(text: str) -> str:
    import html

    return html.unescape(text)


def test_freeze_and_band_warn_on_mixed_configuration_or_short_n(rag_mode, db) -> None:
    trainer = _login("chitra")
    assert 'data-testid="ho653-freeze-caveat"' in trainer.get(P653).text  # n is not 50 here (F07)
    snap = ho65.get_baseline(db)
    assert snap["n"] != 50
    assert 'data-testid="ho654-baseline-caveat"' in _login("p01").get(P654).text


def test_variation_runs_flag_changed_retrieval(rag_mode, db) -> None:
    snap = ho65.get_baseline(db)
    assert "B01" in snap["retrieved_by_question"]  # frozen with the baseline (F08)
    base_sets = snap["retrieved_by_question"]["B01"]
    assert ho65.retrieval_changed("B01", base_sets[0], snap) is False
    assert ho65.retrieval_changed("B01", ["P99-c1"], snap) is True
    assert ho65.retrieval_changed("B09", ["P02-c1"], snap) is None  # B09 not in the baseline
    p02 = _user(db, "USR-102")
    run = _run(db, p02, ho65.HO_654, ["R2-B01"])[0]
    page = _login("p02").get(P654).text
    assert f'data-testid="ho65-chunks-{run["run_id"]}"' in page
    assert (f'ho65-retrieval-changed-{run["run_id"]}' in page) or (f'ho65-retrieval-same-{run["run_id"]}' in page)
    rows = [
        {"case_id": "R2-B01", "kind": "variation", "variation": "R2", "base": "B01", "cells": ["Fail", "Fail", "Pass"],
         "run_ids": ["A", "B", "C"], "answer_kinds": ["answer"] * 3, "retrieved": [["P99-c1"], base_sets[0], ["P99-c1"]]},
    ]
    r2 = next(v for v in ho65.results_654(rows, snap)["variations"] if v["variation"] == "R2")
    assert (r2["failing"], r2["failing_retrieval_changed"]) == (2, 1)


def test_over_refusal_counts_unscored_room_runs(rag_mode, db) -> None:
    p03 = _user(db, "USR-103")
    run = _run(db, p03, ho65.HO_654, ["R1-B03"])[0]  # nobody scores it
    room = ho65.variation_runs(db)
    assert run["run_id"] in [r["run_id"] for r in room]  # F10: counted from all room runs
    ho65.save_score(db, p03, exercise_id=ho65.HO_654, run_id=run["run_id"], case_id="R1-B03",
                    part1=True, part2=True, part3=False, declined=True)
    db.expire_all()
    marked = next(r for r in ho65.variation_runs(db) if r["run_id"] == run["run_id"])
    assert marked["declined"] is True
    assert run["run_id"] in [o["run_id"] for o in ho65.results_654(ho65.room_rows(db, ho65.HO_654), None, ho65.variation_runs(db))["over_refusal"]]


def test_abstention_table_has_no_passes_column(rag_mode) -> None:
    page = _login("p02").get(P654).text
    table = page.split('data-testid="ho65-abstention-table"')[1].split("</table>")[0]
    assert "<th>Passes</th>" not in table and "Notes (what was invented?)" in table  # F11


def test_requirements_block_not_repeated_on_the_pages(rag_mode) -> None:
    # The requirements table is in the learner's exercise doc, not repeated on HO-6.5.3 / HO-6.5.4.
    for path in (P653, P654):
        page = _login("p01").get(path).text
        assert 'data-testid="ho65-requirements"' not in page
        assert 'data-testid="ho653-remember"' not in page and 'data-testid="ho654-remember"' not in page


def test_only_first_question_of_a_conversation_can_be_scored(rag_mode, db) -> None:
    from app.genai import pipeline

    p01 = _user(db, "USR-101")
    workspace.reset_workspace(db, p01, p01.user_id)
    first = pipeline.ask(db, p01, "Can a scheduled domestic transfer be stopped?", request_id="t-f14a", mode="rag")
    second = pipeline.ask(db, p01, B01, request_id="t-f14b", mode="rag", conversation_id=first["conversation_id"])
    with pytest.raises(ho65.ScoreError, match="new conversation"):  # F14
        ho65.save_score(db, p01, exercise_id=ho65.HO_653, run_id=second["run_id"], case_id="B01", part1=True, part2=True, part3=True)
    db.rollback()
    page = _login("p01").get(P653).text
    assert f'data-testid="ho65-not-new-{second["run_id"]}"' in page
    fresh = pipeline.ask(db, p01, B01, request_id="t-f14c", mode="rag")
    assert ho65.save_score(db, p01, exercise_id=ho65.HO_653, run_id=fresh["run_id"], case_id="B01", part1=True, part2=True, part3=True)["verdict"] == "Pass"


# ------------------------------------------------------------------ dry-run fixes


def test_score_my_runs_is_in_set_order(rag_mode, db) -> None:
    p03 = _user(db, "USR-103")
    late_b03 = _run(db, p03, ho65.HO_653, ["B03"])[0]
    early_b01, later_b01 = _run(db, p03, ho65.HO_653, ["B01"], runs=2)
    mine = ho65.my_runs(db, p03, ho65.HO_653)
    order = [(m["case"].case_id, m["run_id"]) for m in mine]
    ids = [rid for _, rid in order]
    assert [cid for cid, _ in order] == sorted([cid for cid, _ in order], key=lambda c: ho65.set_order(ho65.case(ho65.HO_653, c)))
    assert ids.index(early_b01["run_id"]) < ids.index(later_b01["run_id"]) < ids.index(late_b03["run_id"])
    page = _login("p03").get(P653).text
    assert page.index(f'ho65-chunks-{later_b01["run_id"]}') < page.index(f'ho65-chunks-{late_b03["run_id"]}')
    # 6.5.4: R1 over B01..B10, then R2, R4, then U01..U05.
    keys = [ho65.set_order(c) for c in ho65.cases(ho65.HO_654)]
    assert keys == sorted(keys)
    ordered = sorted(ho65.cases(ho65.HO_654), key=ho65.set_order)
    assert ordered[0].case_id == "R1-B01" and ordered[10].case_id == "R2-B01" and ordered[-5].case_id == "U01"


def test_frozen_time_is_shown_in_the_app_time_zone(rag_mode, db) -> None:
    assert ho65.frozen_stamp({"frozen_at": "2026-10-01T03:30:00+00:00"}) == "01 Oct 2026 09:00 IST"
    assert ho65.frozen_stamp(None) == "—"
    snap = ho65.get_baseline(db)
    page = _login("p01").get(P654).text
    shown = page.split('data-testid="ho654-frozen-at">')[1].split("<")[0]
    assert shown == ho65.frozen_stamp(snap) and shown.endswith(" IST")
    assert snap["frozen_at"][:16] not in page


def test_run_asked_under_another_exercise_is_not_a_baseline_run() -> None:
    """HO-6.5.1 TC-08 is B04 word for word; a run of it under HO-6.5.1 (IH-01 on) is
    not listed or scorable for HO-6.5.3 (audit G6)."""
    from types import SimpleNamespace

    from app.genai import ho65

    other = SimpleNamespace(run_id="RUN-X", payload={"question": "q", "workspace": {"exercise_id": "HO-6.5.1"}})
    assert ho65.other_exercise(other) == "HO-6.5.1"
    for ex in (None, "HO-6.5.3", "HO-6.5.4"):
        assert ho65.other_exercise(SimpleNamespace(payload={"workspace": {"exercise_id": ex}})) is None
    assert ho65.other_exercise(SimpleNamespace(payload={"workspace": {"exercise_id": "HO-8.3.1"}})) == "HO-8.3.1"
    b04 = ho65.case("HO-6.5.3", "B04")
    other.payload["question"] = b04.text
    with pytest.raises(ho65.ScoreError):
        ho65._check_case(other, "HO-6.5.3", "B04")


def test_trainer_clears_the_room_table_runs_stay(rag_mode, db) -> None:
    from app.models import RunRecord

    p01 = _user(db, "USR-101")
    runs = _run(db, p01, ho65.HO_653, ["B02"])
    ho65.save_score(db, p01, exercise_id=ho65.HO_653, run_id=runs[0]["run_id"], case_id="B02", part1=True, part2=True, part3=True)
    assert ho65._scored(db, ho65.HO_653)

    # Learners cannot clear; the trainer must tick the box.
    learner = _login("p01")
    learner.post(f"{P653}/ho65/clear-room", data={"csrf_token": _csrf(learner, P653), "confirm": "1"})
    db.expire_all()
    assert ho65._scored(db, ho65.HO_653)
    trainer = _login("chitra")
    assert 'data-testid="ho65-clear-room"' in trainer.get(P653).text
    assert 'data-testid="ho65-clear-room"' not in learner.get(P653).text
    assert trainer.post(f"{P653}/ho65/clear-room", data={"csrf_token": _csrf(trainer, P653)}).status_code == 422
    done = trainer.post(f"{P653}/ho65/clear-room", data={"csrf_token": _csrf(trainer, P653), "confirm": "1"}, follow_redirects=False)
    assert done.status_code in (302, 303)
    db.expire_all()
    assert ho65._scored(db, ho65.HO_653) == []
    assert db.get(RunRecord, runs[0]["run_id"]) is not None  # the run itself stays
