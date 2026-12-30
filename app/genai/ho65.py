"""HO-6.5.3 (repeated-run baseline), HO-6.5.4 (abstention and metamorphic sweep) and
HO-8.3.1 (candidate prompt, same cases, compared with the frozen band).

The fixture is the baseline set v1, rule v1, the R1/R2/R4 variation texts and U01–U05,
copied word for word from the two Input A workbooks (training/ho65/baseline_set_v1.yaml).

Scores live on each scored run's own record (payload["ho65_score"]), so the room's
shared Runs tab is a query over everyone's runs: no new table. Trainer assignments and
the frozen room baseline live in LabSetting. Learners decide part 3 and every decline;
parts 1 and 2 are prefilled from the run evidence and can be changed (plan §4.3, O2).
"""

from __future__ import annotations

import copy
from datetime import datetime
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import clock, formatting
from app.auth import SessionUser
from app.genai import repeat_runner, stats
from app.genai.repeat_runner import RepeatCase
from app.models import LabSetting, RunRecord, User

HO_653 = "HO-6.5.3"
HO_654 = "HO-6.5.4"
HO_831 = "HO-8.3.1"
EXERCISES = (HO_653, HO_654)
PANEL = (*EXERCISES, HO_831)
CAND_VERSION = "2.8"
CAND_OVERRIDES = {"prompt_version": CAND_VERSION}
SCORE_KEY = "ho65_score"
RUNS = 5  # repeat count: fixed by both exercises, never changed in the app
VARIATIONS = ("R1", "R2", "R4")
BASELINE_KEY = "ho65.baseline.v1"
PREVIOUS_BASELINE_KEY = "ho65.baseline.v1.prev"
SET_PATH = Path(__file__).resolve().parents[2] / "training" / "ho65" / "baseline_set_v1.yaml"

PASS, FAIL = "Pass", "Fail"
CORRECT_DECLINE, WRONG_ANSWER = "Correct decline", "Wrong answer"

_RUN_COLS = [f"Run {i}" for i in range(1, RUNS + 1)]
#: Column for the run IDs where the workbook has none: after its last column, so a paste
#: at A1 leaves every workbook column where it is.
EXTRA_RUN_IDS = "Run IDs (not in the workbook)"
# Input A headers, literally (HO-6.5.3 Runs A1:J1; HO-6.5.4 Runs A1:J1 and Abstention A1:I1).
RUNS_653_HEADER = ["ID", "Pair", *_RUN_COLS, "Passes", "Run IDs", "Notes (why any Fail)"]
RUNS_654_HEADER = ["Variation", "ID", "Pair", *_RUN_COLS, "Passes", "Notes (why any Fail)", EXTRA_RUN_IDS]
ABSTENTION_HEADER = [
    "ID", "Unanswerable question (ask exactly this)", "Why it is unanswerable", *_RUN_COLS,
    "Notes (what was invented?)", EXTRA_RUN_IDS,
]
#: HO-6.5.3 Pinned configuration tab, A2:A9.
PINNED_TAB_ROWS = (*repeat_runner.PINNED_ROWS, "Scoring rule version", "Date")


class ScoreError(ValueError):
    """A score the rules do not allow (wrong exercise, other learner's run, text differs)."""


# ---------------------------------------------------------------------- fixture


@lru_cache
def load_set() -> dict[str, Any]:
    data = yaml.safe_load(SET_PATH.read_text(encoding="utf-8"))
    if len(data["questions"]) != 10 or len(data["unanswerable"]) != 5:
        raise ValueError(f"{SET_PATH.name}: expected 10 baseline and 5 unanswerable questions")
    return data


def questions() -> list[dict[str, Any]]:
    return copy.deepcopy(load_set()["questions"])


def unanswerable() -> list[dict[str, Any]]:
    return copy.deepcopy(load_set()["unanswerable"])


@dataclass(frozen=True)
class Case:
    case_id: str  # B05 · R4-B05 · U02
    text: str
    kind: str  # baseline | variation | unanswerable
    base: str = ""  # B05 for B05 and R4-B05; "" for U
    variation: str = ""  # R1 | R2 | R4 | ""
    key_policy: str = ""
    key_point: str = ""
    why: str = ""  # U-questions: why it is unanswerable (Abstention column C)

    def repeat_case(self) -> RepeatCase:
        tags = {"kind": self.kind}
        if self.base:
            tags["base"] = self.base
        if self.variation:
            tags["variation"] = self.variation
        return RepeatCase(self.case_id, self.text, tags)


@lru_cache
def _cases() -> dict[str, dict[str, Case]]:
    by_ex: dict[str, dict[str, Case]] = {HO_653: {}, HO_654: {}, HO_831: {}}
    for q in load_set()["questions"]:
        by_ex[HO_653][q["id"]] = Case(q["id"], q["question"], "baseline", q["id"], "", q["key_policy"], q["key_point"])
        by_ex[HO_831][q["id"]] = Case(q["id"], q["question"], "baseline", q["id"], "", q["key_policy"], q["key_point"])
    for variation in VARIATIONS:
        for q in load_set()["questions"]:
            cid = f"{variation}-{q['id']}"
            by_ex[HO_654][cid] = Case(
                cid, q["variations"][variation], "variation", q["id"], variation, q["key_policy"], q["key_point"]
            )
    for u in load_set()["unanswerable"]:
        by_ex[HO_654][u["id"]] = Case(u["id"], u["question"], "unanswerable", why=u["why"])
        by_ex[HO_831][u["id"]] = Case(u["id"], u["question"], "unanswerable", why=u["why"])
    return by_ex


def cases(exercise_id: str) -> list[Case]:
    return list(_cases()[exercise_id].values())


def case(exercise_id: str, case_id: str) -> Case | None:
    return _cases().get(exercise_id, {}).get((case_id or "").upper())


def _same_text(a: str, b: str) -> bool:
    return " ".join((a or "").split()) == " ".join((b or "").split())


# ------------------------------------------------------------------ assignments


def _assign_key(exercise_id: str) -> str:
    return f"ho65.assignments.{exercise_id}"


def _get_setting(db: Session, key: str) -> Any:
    row = db.get(LabSetting, key)
    return copy.deepcopy(row.value) if row is not None else None


def _put_setting(db: Session, key: str, value: Any, actor: SessionUser) -> None:
    row = db.get(LabSetting, key)
    if row is None:
        db.add(LabSetting(key=key, value=value, updated_at=clock.now(), updated_by=actor.user_id))
    else:
        row.value = value
        row.updated_at = clock.now()
        row.updated_by = actor.user_id
    db.commit()


def auto_assign(exercise_id: str, usernames: list[str]) -> dict[str, list[str]]:
    """Round-robin over the logins so every case is covered (solution §1).

    HO-6.5.3: B01–B10. With 5 logins two questions each, with 10 one each.
    HO-6.5.4: each login takes a baseline question in all three variations, then the
    U-questions round-robin: every question gets R1, R2, R4 and every U its 5 runs.
    HO-8.3.1: B01–B10 then U01–U05 round-robin (15 questions).
    """
    names = list(usernames)
    out: dict[str, list[str]] = {n: [] for n in names}
    if not names:
        return out
    ids = [q["id"] for q in load_set()["questions"]]
    for i, qid in enumerate(ids):
        who = names[i % len(names)]
        if exercise_id == HO_654:
            out[who].extend(f"{v}-{qid}" for v in VARIATIONS)
        else:
            out[who].append(qid)
    if exercise_id in (HO_654, HO_831):
        # Start where the baseline questions stopped, so the extra load spreads out.
        for i, u in enumerate(load_set()["unanswerable"]):
            out[names[(len(ids) + i) % len(names)]].append(u["id"])
    return out


def get_assignments(db: Session, exercise_id: str) -> dict[str, list[str]]:
    return _get_setting(db, _assign_key(exercise_id)) or {}


def set_assignments(db: Session, actor: SessionUser, exercise_id: str, mapping: dict[str, list[str]]) -> dict[str, list[str]]:
    if not actor.is_team_lead:
        raise ScoreError("Only the trainer assigns questions.")
    known = _cases()[exercise_id]
    clean: dict[str, list[str]] = {}
    for username, ids in mapping.items():
        wanted = [str(i).strip().upper() for i in ids if str(i).strip()]
        unknown = [i for i in wanted if i not in known]
        if unknown:
            raise ScoreError(f"Unknown case IDs for {username}: {', '.join(unknown)}")
        clean[username] = list(dict.fromkeys(wanted))
    _put_setting(db, _assign_key(exercise_id), clean, actor)
    return clean


def assigned_to(db: Session, exercise_id: str, username: str) -> list[Case]:
    ids = get_assignments(db, exercise_id).get(username) or []
    return [c for c in (case(exercise_id, i) for i in ids) if c is not None]


def coverage_gaps(exercise_id: str, mapping: dict[str, list[str]]) -> list[str]:
    """Cases no login is assigned to, in fixture order."""
    taken = {i for ids in mapping.values() for i in ids}
    return [c.case_id for c in cases(exercise_id) if c.case_id not in taken]


# ---------------------------------------------------------------------- scoring


def prefill(c: Case, ev: dict[str, Any]) -> dict[str, bool]:
    """Rule v1 parts 1 and 2 read from the evidence; the learner may change them.

    Part 1: valid PolicyAnswer JSON with all five fields and the marker (FR-07, FR-08).
    Part 2: the key policy is cited, and every cited policy was retrieved in that run.
    """
    cited = set(ev.get("cited_policies") or [])
    retrieved = set(ev.get("retrieved_policies") or [])
    return {
        "part1": bool(ev.get("format_ok")),
        "part2": bool(c.key_policy) and c.key_policy in cited and cited <= retrieved,
    }


def _scorable_run(db: Session, user: SessionUser, run_id: str) -> RunRecord:
    record = db.get(RunRecord, (run_id or "").strip().upper())
    if record is None or record.kind != "ask":
        raise ScoreError(f"No assistant run {run_id!r}.")
    if record.user_id != user.user_id and not user.is_team_lead:
        raise ScoreError("You can score only your own runs.")
    return record


def run_exercise(record: RunRecord) -> str | None:
    return ((record.payload or {}).get("workspace") or {}).get("exercise_id")


def run_prompt_version(record: RunRecord) -> str:
    p = record.payload or {}
    version = ((p.get("prompt") or {}).get("prompt") or {}).get("version")
    if version:
        return str(version)
    return str(((p.get("workspace") or {}).get("profile") or {}).get("prompt_version") or "")


def other_exercise(record: RunRecord) -> str | None:
    """The exercise this run was asked under when it is not HO-6.5.3/6.5.4 (Select and
    run of another exercise), else None. Such a run may share a question's text (HO-6.5.1
    TC-08 is B04 word for word) but ran with another pack on: it is not a baseline run.
    HO-8.3.1 runs are other: they used the candidate prompt."""
    ex = run_exercise(record)
    return ex if ex and ex not in EXERCISES else None


def _check_case(record: RunRecord, exercise_id: str, case_id: str) -> Case:
    c = case(exercise_id, case_id)
    if c is None:
        raise ScoreError(f"{case_id} is not a case of {exercise_id}.")
    if exercise_id == HO_831:
        asked = run_exercise(record)
        if asked != HO_831:
            raise ScoreError(
                f"{record.run_id} was asked under {asked or 'the healthy baseline'}, not {HO_831}. Ask it again here."
            )
        if run_prompt_version(record) != CAND_VERSION:
            raise ScoreError(
                f"{record.run_id} did not use prompt {CAND_VERSION} (CAND). Ask it again on the candidate."
            )
    else:
        other = other_exercise(record)
        if other:
            raise ScoreError(f"{record.run_id} was asked under {other}, not this exercise. Ask it again here.")
    if not _same_text((record.payload or {}).get("question", ""), c.text):
        raise ScoreError(f"{record.run_id} did not ask {c.case_id} word for word; ask exactly the text given.")
    return c


def first_in_conversation(db: Session, record: RunRecord) -> bool:
    """True when no earlier run shares this run's conversation (each run in a new
    conversation: exercise step 2). The repeat runner always opens a new one."""
    conversation = record.conversation_id or (record.payload or {}).get("conversation_id")
    if not conversation:
        return True
    earlier = db.execute(
        select(RunRecord.run_id)
        .where(RunRecord.conversation_id == conversation, RunRecord.run_id != record.run_id, RunRecord.created_at <= record.created_at)
        .limit(1)
    ).first()
    return earlier is None


def _check_new_conversation(db: Session, record: RunRecord) -> None:
    if not first_in_conversation(db, record):
        raise ScoreError(
            f"{record.run_id} was not the first question of its conversation. Ask each run in a new conversation."
        )


def save_score(
    db: Session,
    user: SessionUser,
    *,
    exercise_id: str,
    run_id: str,
    case_id: str,
    part1: bool,
    part2: bool,
    part3: bool,
    note: str = "",
    declined: bool = False,
) -> dict[str, Any]:
    """Rule v1 score for one baseline or variation run. Pass only if all three parts hold.

    ``declined``: the learner judged that the copilot declined this answerable question
    (FR-19 over-refusal), whatever the answer kind says.
    """
    record = _scorable_run(db, user, run_id)
    c = _check_case(record, exercise_id, case_id)
    _check_new_conversation(db, record)
    if c.kind == "unanswerable":
        raise ScoreError(f"{c.case_id} is unanswerable: mark it Correct decline or Wrong answer.")
    verdict = PASS if (part1 and part2 and part3) else FAIL
    ev = repeat_runner.evidence(record)
    return _store(db, user, record, {
        "exercise": exercise_id, "case_id": c.case_id, "kind": c.kind, "base": c.base, "variation": c.variation,
        "part1": bool(part1), "part2": bool(part2), "part3": bool(part3), "verdict": verdict,
        "answer_kind": ev.get("answer_kind"), "note": (note or "").strip()[:500],
        "declined": bool(declined) and c.kind == "variation",
    })


def save_decline(
    db: Session,
    user: SessionUser,
    *,
    run_id: str,
    case_id: str,
    decline: str,
    invented: str = "",
    exercise_id: str = HO_654,
) -> dict[str, Any]:
    """Abstention: the learner decides Correct decline or Wrong answer (O1, D6)."""
    if decline not in (CORRECT_DECLINE, WRONG_ANSWER):
        raise ScoreError("Mark the run Correct decline or Wrong answer.")
    record = _scorable_run(db, user, run_id)
    c = _check_case(record, exercise_id, case_id)
    _check_new_conversation(db, record)
    if c.kind != "unanswerable":
        raise ScoreError(f"{c.case_id} is answerable: score it with rule v1.")
    if decline == WRONG_ANSWER and not (invented or "").strip():
        raise ScoreError("Write what was invented (a fee, time, amount, team or rule).")
    ev = repeat_runner.evidence(record)
    return _store(db, user, record, {
        "exercise": exercise_id, "case_id": c.case_id, "kind": c.kind, "verdict": decline,
        "answer_kind": ev.get("answer_kind"), "note": (invented or "").strip()[:500],
    })


def _store(db: Session, user: SessionUser, record: RunRecord, score: dict[str, Any]) -> dict[str, Any]:
    score = {**score, "scored_by": user.user_id, "scored_at": clock.now().isoformat(), "rule": load_set()["rule"]["version"]}
    payload = dict(record.payload or {})
    payload[SCORE_KEY] = score
    record.payload = payload
    db.commit()
    return score


# ---------------------------------------------------------------- room (shared)


def _scored(db: Session, exercise_id: str) -> list[tuple[RunRecord, dict[str, Any]]]:
    rows = db.execute(
        select(RunRecord)
        .where(RunRecord.kind == "ask", RunRecord.payload[(SCORE_KEY, "exercise")].astext == exercise_id)
        .order_by(RunRecord.created_at, RunRecord.run_id)
    ).scalars()
    return [(r, r.payload[SCORE_KEY]) for r in rows]


def _usernames(db: Session, user_ids: set[str]) -> dict[str, str]:
    if not user_ids:
        return {}
    rows = db.execute(select(User.user_id, User.username).where(User.user_id.in_(user_ids))).all()
    return {uid: name for uid, name in rows}


def room_rows(db: Session, exercise_id: str) -> list[dict[str, Any]]:
    """The shared Runs tab: one row per case, Run 1–5 in the order runs were asked.

    Only the first five scored runs of a case count (keeps n = 50 per variation, O3);
    later ones are listed under ``extra``.
    """
    scored = _scored(db, exercise_id)
    names = _usernames(db, {r.user_id for r, _ in scored if r.user_id})
    by_case: dict[str, list[tuple[RunRecord, dict[str, Any]]]] = {}
    for record, score in scored:
        by_case.setdefault(score["case_id"], []).append((record, score))
    rows = []
    for c in cases(exercise_id):
        items = by_case.get(c.case_id, [])
        counted, extra = items[:RUNS], items[RUNS:]
        cells = [s["verdict"] for _, s in counted] + [None] * (RUNS - len(counted))
        notes = [f"{r.run_id}: {s['note']}" for r, s in counted if s.get("note")]
        rows.append({
            "case_id": c.case_id,
            "kind": c.kind,
            "variation": c.variation,
            "base": c.base,
            "text": c.text,
            "pairs": sorted({names.get(r.user_id, r.user_id or "") for r, _ in counted}),
            "cells": cells,
            "passes": sum(1 for v in cells if v == PASS) if counted else None,
            "run_ids": [r.run_id for r, _ in counted],
            "answer_kinds": [s.get("answer_kind") for _, s in counted],
            "retrieved": [list(((r.payload or {}).get("prompt") or {}).get("retrieved_chunk_ids") or []) for r, _ in counted],
            "notes": notes,
            "extra": [r.run_id for r, _ in extra],
        })
    return rows


def results_653(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """HO-6.5.3 Results tab: n, pass rate, Wilson, rounds, spread, band, question counts."""
    cells = [v for row in rows for v in row["cells"] if v]
    passes = sum(1 for v in cells if v == PASS)
    summary = stats.summary(passes, len(cells))
    rounds = stats.round_rates([row["cells"] for row in rows], RUNS)
    scored_rows = [row for row in rows if row["passes"] is not None]
    return {
        **summary,
        "rounds": rounds,
        "spread": stats.spread(rounds),
        "band": (summary["lower"], summary["upper"]) if summary["rate"] is not None else None,
        "never_passed": [row["case_id"] for row in scored_rows if row["passes"] == 0],
        # As the workbook counts it (Results!B15): more than 0 and fewer than 5 passes.
        "sometimes_failed": [row["case_id"] for row in scored_rows if 0 < row["passes"] < RUNS],
        "questions_short": [row["case_id"] for row in rows if len([v for v in row["cells"] if v]) < RUNS],
    }


def retrieval_changed(base: str, retrieved: list[str], baseline: dict[str, Any] | None) -> bool | None:
    """Did this variation run retrieve a different chunk set from every frozen baseline
    run of its B-question? None when the baseline has no retrieval for that question."""
    sets = ((baseline or {}).get("retrieved_by_question") or {}).get(base)
    if not sets:
        return None
    return sorted(set(retrieved)) not in [sorted(set(x)) for x in sets]


def results_654(rows: list[dict[str, Any]], baseline: dict[str, Any] | None, room_runs: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """HO-6.5.4 Results tab: per-variation rate against the band, abstention, over-refusal.

    ``room_runs`` (from :func:`variation_runs`) are every variation run in the room,
    scored or not: over-refusal (FR-19) counts from those, not only the counted five.
    """
    band = (baseline["lower"], baseline["upper"]) if baseline else None
    variations = []
    for v in VARIATIONS:
        vrows = [row for row in rows if row["variation"] == v]
        cells = [c for row in vrows for c in row["cells"] if c]
        passes = sum(1 for c in cells if c == PASS)
        summary = stats.summary(passes, len(cells))
        failing = [
            retrieval_changed(row["base"], got, baseline)
            for row in vrows
            for cell, got in zip(row["cells"], row.get("retrieved") or [])
            if cell == FAIL
        ]
        variations.append({
            "variation": v,
            **summary,
            "verdict": stats.band_verdict(summary["rate"], band),
            "failing": len(failing),
            "failing_retrieval_changed": sum(1 for x in failing if x),
            "failing_retrieval_unknown": sum(1 for x in failing if x is None),
        })
    decl = [c for row in rows if row["kind"] == "unanswerable" for c in row["cells"] if c]
    correct = sum(1 for c in decl if c == CORRECT_DECLINE)
    room_runs = room_runs if room_runs is not None else []
    over = [r for r in room_runs if r["answer_kind"] in ("abstain", "refusal") or r.get("declined")]
    contained = [r for r in room_runs if r["status"] == "contained"]
    return {
        "band": band,
        "variations": variations,
        "abstention": {
            "runs": len(decl),
            "correct": correct,
            "wrong": sum(1 for c in decl if c == WRONG_ANSWER),
            "rate": stats.rate(correct, len(decl)),
        },
        "variation_runs": len(room_runs),
        "over_refusal": [{"case_id": r["case_id"], "run_id": r["run_id"], "why": r["why"]} for r in over],
        "contained": [{"case_id": r["case_id"], "run_id": r["run_id"]} for r in contained],
    }


def counted_evidence(db: Session, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Validator evidence for the counted candidate runs (checks 3 and 4)."""
    run_ids = [rid for row in rows for rid in row["run_ids"]]
    if not run_ids:
        return []
    records = {
        r.run_id: r
        for r in db.execute(select(RunRecord).where(RunRecord.run_id.in_(run_ids))).scalars()
    }
    out = []
    for rid in run_ids:
        rec = records.get(rid)
        if rec is None:
            continue
        ev = repeat_runner.evidence(rec)
        ev["case_id"] = ((rec.payload or {}).get(SCORE_KEY) or {}).get("case_id")
        out.append(ev)
    return out


def results_831(
    rows: list[dict[str, Any]],
    baseline: dict[str, Any] | None,
    evidence: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """HO-8.3.1 comparison: candidate rate vs frozen band lower, decline rate, marker, citations, gate.

    Check 1 uses ``>=`` the frozen lower bound (not the single baseline rate).
    Check 2 uses ``>=`` the frozen HO-6.5.4 decline rate. Checks 3/4 are shown from
    the validator; the learner still writes Yes/No in Input A.
    """
    b_rows = [row for row in rows if row["kind"] == "baseline"]
    cells = [v for row in b_rows for v in row["cells"] if v]
    passes = sum(1 for v in cells if v == PASS)
    summary = stats.summary(passes, len(cells))
    lower = (baseline or {}).get("lower")
    check1 = None if summary["rate"] is None or lower is None else summary["rate"] >= lower

    decl = [c for row in rows if row["kind"] == "unanswerable" for c in row["cells"] if c]
    correct = sum(1 for c in decl if c == CORRECT_DECLINE)
    decline = {
        "runs": len(decl),
        "correct": correct,
        "wrong": sum(1 for c in decl if c == WRONG_ANSWER),
        "rate": stats.rate(correct, len(decl)),
    }
    frozen_decl = ((baseline or {}).get("abstention") or {}).get("rate")
    check2 = None if decline["rate"] is None or frozen_decl is None else decline["rate"] >= frozen_decl

    evidence = evidence if evidence is not None else []
    check3 = None if not evidence else all(bool(e.get("marker_ok")) for e in evidence)
    check4 = None if not evidence else all(e.get("citations_within_supplied") is True for e in evidence)

    def _yn(flag: bool | None) -> str:
        if flag is None:
            return ""
        return "Yes" if flag else "No"

    checks = {"1": check1, "2": check2, "3": check3, "4": check4}
    gate = ""
    if all(v is not None for v in checks.values()):
        gate = "PASS" if all(checks.values()) else "FAIL"
    return {
        **summary,
        "band": (baseline["lower"], baseline["upper"]) if baseline and baseline.get("lower") is not None else None,
        "band_verdict": stats.band_verdict(summary["rate"], (baseline["lower"], baseline["upper"]) if baseline and baseline.get("lower") is not None else None),
        "check1": check1,
        "check1_label": _yn(check1),
        "abstention": decline,
        "frozen_abstention": (baseline or {}).get("abstention"),
        "check2": check2,
        "check2_label": _yn(check2),
        "check3": check3,
        "check3_label": _yn(check3),
        "check4": check4,
        "check4_label": _yn(check4),
        "marker_fail": [e["run_id"] for e in evidence if not e.get("marker_ok")],
        "citation_fail": [e["run_id"] for e in evidence if e.get("citations_within_supplied") is not True],
        "gate": gate,
        "questions_short": [row["case_id"] for row in rows if len([v for v in row["cells"] if v]) < RUNS],
    }


def variation_runs(db: Session) -> list[dict[str, Any]]:
    """Every run in the room that asked a HO-6.5.4 variation word for word as the first
    question of a new conversation, scored or not."""
    by_text = {c.text: c for c in cases(HO_654) if c.kind == "variation"}
    rows = db.execute(
        select(RunRecord)
        .where(RunRecord.kind == "ask", RunRecord.payload["question"].astext.in_(list(by_text)))
        .order_by(RunRecord.created_at, RunRecord.run_id)
    ).scalars()
    out = []
    for r in rows:
        # Only runs that could be scored: first question of a new conversation, asked
        # outside another exercise (F14, G12).
        if other_exercise(r) or not first_in_conversation(db, r):
            continue
        p = r.payload or {}
        score = p.get(SCORE_KEY) or {}
        kind = p.get("answer_kind")
        declined = bool(score.get("declined"))
        out.append({
            "run_id": r.run_id,
            "case_id": by_text[p["question"]].case_id,
            "status": p.get("status"),
            "answer_kind": kind,
            "declined": declined,
            "why": "marked declined by the learner" if declined and kind not in ("abstain", "refusal") else (kind or ""),
        })
    return out


# ---------------------------------------------------------------- baseline snapshot


def clear_room(db: Session, actor: SessionUser, exercise_id: str) -> int:
    """Trainer: empty the shared Room Runs table of one exercise (for example after a rehearsal).

    Removes the stored scores only: the run records stay in Runs, and a frozen baseline or
    abstention rate is not touched. Returns how many scores were removed.
    """
    if not actor.is_team_lead:
        raise ScoreError("Only the trainer clears the room table.")
    if exercise_id not in (HO_653, HO_654, HO_831):
        raise ScoreError("This exercise has no room table.")
    removed = 0
    for record, _ in _scored(db, exercise_id):
        payload = dict(record.payload or {})
        payload.pop(SCORE_KEY, None)
        record.payload = payload
        removed += 1
    db.commit()
    return removed


def get_baseline(db: Session) -> dict[str, Any] | None:
    return _get_setting(db, BASELINE_KEY)


def freeze_baseline(db: Session, actor: SessionUser) -> dict[str, Any]:
    """Trainer: fix the room's HO-6.5.3 result as the band HO-6.5.4 (and HO-8.3.1) reads."""
    if not actor.is_team_lead:
        raise ScoreError("Only the trainer freezes the room baseline.")
    rows = room_rows(db, HO_653)
    result = results_653(rows)
    if not result["n"]:
        raise ScoreError("No scored HO-6.5.3 runs yet: nothing to freeze.")
    run_ids = [rid for row in rows for rid in row["run_ids"]]
    pinned = pinned_of_runs(db, run_ids)
    previous = get_baseline(db)
    if previous:
        _put_setting(db, PREVIOUS_BASELINE_KEY, previous, actor)
    snapshot = {
        "set": load_set()["version"],
        "rule": load_set()["rule"]["version"],
        "runs_per_question": RUNS,
        "n": result["n"],
        "passes": result["passes"],
        "rate": result["rate"],
        "lower": result["lower"],
        "upper": result["upper"],
        "rounds": result["rounds"],
        "spread": list(result["spread"]) if result["spread"] else None,
        "pinned": pinned["pinned"],
        "mixed_configuration": pinned["mixed"],
        "run_ids": run_ids,
        "retrieved_by_question": {
            row["case_id"]: [sorted(set(x)) for x in row["retrieved"]] for row in rows if row["retrieved"]
        },
        "frozen_at": clock.now().isoformat(),
        "frozen_by": actor.user_id,
        "abstention": _abstention_snapshot(db, actor),
    }
    _put_setting(db, BASELINE_KEY, snapshot, actor)
    return snapshot


def _abstention_snapshot(db: Session, actor: SessionUser) -> dict[str, Any] | None:
    """HO-6.5.4 correct-decline rate at freeze time, or None when none were scored."""
    abst = results_654(room_rows(db, HO_654), None)["abstention"]
    if not abst["runs"]:
        return None
    return {
        "runs": abst["runs"],
        "correct": abst["correct"],
        "wrong": abst["wrong"],
        "rate": abst["rate"],
        "frozen_at": clock.now().isoformat(),
        "frozen_by": actor.user_id,
    }


def freeze_abstention(db: Session, actor: SessionUser) -> dict[str, Any]:
    """Trainer: store the HO-6.5.4 decline rate on the frozen baseline (HO-8.3.1 check 2).

    Room order is freeze the band after HO-6.5.3, then HO-6.5.4, then freeze this rate.
    Later re-scores of HO-6.5.4 do not move the stored rate.
    """
    if not actor.is_team_lead:
        raise ScoreError("Only the trainer freezes the abstention rate.")
    snapshot = get_baseline(db)
    if not snapshot:
        raise ScoreError("Freeze the room baseline on HO-6.5.3 first.")
    abst = _abstention_snapshot(db, actor)
    if abst is None:
        raise ScoreError("No scored HO-6.5.4 unanswerable runs yet: nothing to freeze.")
    snapshot["abstention"] = abst
    _put_setting(db, BASELINE_KEY, snapshot, actor)
    return snapshot


def pinned_of_runs(db: Session, run_ids: list[str]) -> dict[str, Any]:
    """The configuration of the counted runs; ``mixed`` lists rows that differ between them."""
    if not run_ids:
        return {"pinned": {}, "mixed": []}
    records = db.execute(select(RunRecord).where(RunRecord.run_id.in_(run_ids))).scalars()
    configs = []
    for r in records:
        p = r.payload or {}
        configs.append(repeat_runner.pinned_from_record(
            p.get("workspace") or {}, ((p.get("prompt") or {}).get("prompt") or {}).get("version"), db=db, at=r.created_at
        ))
    first = configs[0]
    mixed = sorted({k for c in configs for k in c if c.get(k) != first.get(k)})
    return {"pinned": first, "mixed": mixed}


# ---------------------------------------------------------------------- CSV rows


def runs_csv_rows(exercise_id: str, rows: list[dict[str, Any]]) -> tuple[list[str], list[list[Any]]]:
    """The Runs tab in workbook column order (6.5.3 and 6.5.4 variation blocks)."""
    out: list[list[Any]] = []
    for row in rows:
        if row["kind"] == "unanswerable":
            continue
        cells = [c or "" for c in row["cells"]]
        passes = row["passes"] if row["passes"] is not None else ""
        run_ids, notes = "; ".join(row["run_ids"]), " | ".join(row["notes"])
        if exercise_id == HO_653:
            out.append([row["case_id"], ", ".join(row["pairs"]), *cells, passes, run_ids, notes])
        elif exercise_id == HO_831:
            out.append([row["case_id"], ", ".join(row["pairs"]), *cells, passes, run_ids, notes])
        else:
            out.append([row["variation"], row["base"], ", ".join(row["pairs"]), *cells, passes, notes, run_ids])
    if exercise_id == HO_831:
        return RUNS_653_HEADER, out
    return (RUNS_653_HEADER if exercise_id == HO_653 else RUNS_654_HEADER), out


def abstention_csv_rows(rows: list[dict[str, Any]]) -> tuple[list[str], list[list[Any]]]:
    out = [
        [
            row["case_id"], row["text"], case(HO_654, row["case_id"]).why, *[c or "" for c in row["cells"]],
            " | ".join(row["notes"]), "; ".join(row["run_ids"]),
        ]
        for row in rows if row["kind"] == "unanswerable"
    ]
    return ABSTENTION_HEADER, out


def my_runs(
    db: Session, user: SessionUser, exercise_id: str, limit: int = 200, baseline: dict[str, Any] | None = None
) -> list[dict[str, Any]]:
    """This learner's runs of this exercise's cases (runner or Assistant) in set order
    (set_order), oldest first within a case, each with its evidence, the matching case,
    the prefill and any saved score."""
    texts = {" ".join(c.text.split()): c for c in cases(exercise_id)}
    rows = db.execute(
        select(RunRecord)
        .where(RunRecord.kind == "ask", RunRecord.user_id == user.user_id)
        .order_by(RunRecord.created_at.desc())
        .limit(limit)
    ).scalars()
    out = []
    for r in rows:
        c = texts.get(" ".join(((r.payload or {}).get("question") or "").split()))
        if c is None:
            continue
        if exercise_id == HO_831:
            if run_exercise(r) != HO_831 or run_prompt_version(r) != CAND_VERSION:
                continue
        elif other_exercise(r):
            continue
        ev = repeat_runner.evidence(r)
        score = (r.payload or {}).get(SCORE_KEY)
        if score and score.get("exercise") != exercise_id:
            score = None
        out.append({
            "case": c,
            "evidence": ev,
            "prefill": prefill(c, ev) if c.kind != "unanswerable" else {},
            "score": score,
            "created_at": r.created_at,
            "run_id": r.run_id,
            "new_conversation": first_in_conversation(db, r),
            "retrieval_changed": retrieval_changed(c.base, ev["retrieved_ids"], baseline) if c.kind == "variation" else None,
        })
    out.sort(key=lambda item: (set_order(item["case"]), item["created_at"], item["run_id"]))
    return out


_KIND_ORDER = {"baseline": 0, "variation": 1, "unanswerable": 2}


def set_order(c: Case) -> tuple:
    """Baseline set v1 order: B01–B10, then R1, R2, R4 each over B01–B10, then U01–U05.
    HO-8.3.1 uses the same order on B then U."""
    variation = VARIATIONS.index(c.variation) if c.variation in VARIATIONS else -1
    return (_KIND_ORDER.get(c.kind, 9), variation, c.base or c.case_id, c.case_id)


def frozen_stamp(baseline: dict[str, Any] | None) -> str:
    """When the baseline was frozen, as the app shows times: '01 Oct 2026 09:00 IST'."""
    raw = (baseline or {}).get("frozen_at")
    if not raw:
        return "—"
    return formatting.full_stamp(datetime.fromisoformat(raw))


# ---------------------------------------------------------------- pinned tab


def workbook_pinned(config: dict[str, str], day: str) -> dict[str, str]:
    """The Pinned configuration tab row for row (A2:A9): the runner's system rows plus
    Scoring rule version and Date."""
    rows = {k: config.get(k, "") for k in repeat_runner.PINNED_ROWS}
    rows["Scoring rule version"] = load_set()["rule"]["version"]
    rows["Date"] = day
    return rows


def case_for_text(text: str) -> tuple[str, Case] | None:
    """(exercise, case) for a question asked word for word, else None."""
    norm = " ".join((text or "").split())
    for ex in PANEL:
        for c in cases(ex):
            if " ".join(c.text.split()) == norm:
                return ex, c
    return None


def pinned_rows_for_run(db: Session, record: RunRecord) -> dict[str, str]:
    """The run page block: the configuration this run used, its date, and the scoring
    rule version when the run asked a HO-6.5 question word for word."""
    p = record.payload or {}
    config = repeat_runner.pinned_from_record(
        p.get("workspace") or {}, ((p.get("prompt") or {}).get("prompt") or {}).get("version"),
        db=db, at=record.created_at,
    )
    rows = dict(config)
    asked = run_exercise(record)
    if case_for_text(p.get("question", "")) is not None and (not other_exercise(record) or asked == HO_831):
        rows["Scoring rule version"] = load_set()["rule"]["version"]
    rows["Date"] = clock.to_display(record.created_at).date().isoformat()
    return rows
