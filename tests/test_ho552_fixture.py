"""HO-5.5.2 fixture integrity, gold rates, planted case, overlap baselines."""

from __future__ import annotations

from pathlib import Path

from app.genai import ho552

ROOT = Path(__file__).resolve().parents[1]
TRAINER = ROOT / "training" / "ho552" / "trainer"
LEARNER_FIXTURE = ROOT / "training" / "ho552" / "fixture"


def test_counts_and_version() -> None:
    meta = ho552.load_bundle()["meta"]
    assert meta["version"] == "HO-5.5.2-fixture-v1"
    assert len(ho552.claims_for_split("scoring")) == 21
    assert len(ho552.claims_for_split("validation")) == 9
    answers = ho552.load_bundle()["answers"]
    assert sum(1 for a in answers.values() if a["split"] == "scoring") == 10
    assert sum(1 for a in answers.values() if a["split"] == "validation") == 5


def test_planted_passage_and_grounded_but_wrong() -> None:
    passages = ho552.load_bundle()["passages"]
    planted = passages["P02-v1.0-planted"]
    assert planted["planted"] is True
    assert planted.get("effective_from") in (None, "")
    gold = ho552.load_gold()
    assert gold["A02-c1"]["supported"] == "Yes" and gold["A02-c1"]["correct"] == "Incorrect"
    assert gold["A02-c2"]["supported"] == "Yes" and gold["A02-c2"]["correct"] == "Incorrect"
    assert gold["V02-c1"]["supported"] == "Yes" and gold["V02-c1"]["correct"] == "Incorrect"
    a02 = ho552.load_bundle()["answers"]["A02"]
    assert a02["passage_ids"] == ["P02-v1.0-planted"]


def test_scoring_gold_rates_match_solution() -> None:
    rates = ho552.scoring_rates()
    assert rates["n"] == 21
    assert rates["supported"] == 17
    assert rates["unsupported"] == 4
    assert rates["incorrect"] == 6
    assert rates["grounded_but_wrong"] == 2
    assert round(rates["groundedness_rate"], 2) == 0.81
    assert round(rates["unsupported_claim_rate"], 2) == 0.19
    assert round(rates["factual_error_rate"], 2) == 0.29


def test_overlap_judge_baselines_solution_4_1() -> None:
    scoring = ho552.claims_for_split("scoring")
    gold = ho552.load_gold()

    def check(threshold: float, agree: int, disagree: set[str], kappa: float) -> None:
        rows = ho552.judge_overlap(scoring, threshold=threshold)
        assert all(r["judge_kind"] == "word_overlap" for r in rows)
        yt = ["Supported" if gold[r["claim_id"]]["supported"] == "Yes" else "Not supported" for r in rows]
        yp = [r["verdict"] for r in rows]
        assert sum(t == p for t, p in zip(yt, yp)) == agree
        got = {r["claim_id"] for r, t, p in zip(rows, yt, yp) if t != p}
        assert got == disagree
        assert round(ho552.cohen_kappa(yt, yp), 2) == kappa

    check(0.5, 18, {"A02-c2", "A08-c2", "A09-c2"}, 0.49)
    check(0.8, 19, {"A02-c2", "A09-c2"}, 0.69)

    val = ho552.claims_for_split("validation")
    rows = ho552.judge_overlap(val, threshold=0.8)
    yt = ["Supported" if gold[r["claim_id"]]["supported"] == "Yes" else "Not supported" for r in rows]
    yp = [r["verdict"] for r in rows]
    disagree = {r["claim_id"] for r, t, p in zip(rows, yt, yp) if t != p}
    assert disagree == {"V02-c1"}
    assert sum(t == p for t, p in zip(yt, yp)) == 8
    prec, tp, pred_pos = ho552.precision_supported(yt, yp)
    assert pred_pos == 6 and tp == 6 and prec == 1.0


def test_trainer_gold_not_inside_learner_fixture_dir() -> None:
    fixture_files = {p.name for p in LEARNER_FIXTURE.iterdir() if p.is_file()}
    assert "gold_labels.yaml" not in fixture_files
    assert (TRAINER / "gold_labels.yaml").is_file()


def test_ho552_registered_in_lab() -> None:
    from app.genai import exercises as exercise_registry

    ex = exercise_registry.get("HO-5.5.2")
    assert ex is not None
    assert ex.module == "Module 5"
    assert ex.minutes == 85
    assert ex.uses_assistant is False
    assert ex.faults == ()
    assert ex.pack == ""
