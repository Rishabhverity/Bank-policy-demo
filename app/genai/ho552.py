"""HO-5.5.2 groundedness fixture loader and word-overlap judge (notebook fallback)."""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]
HO552_DIR = ROOT / "training" / "ho552"
FIXTURE_DIR = HO552_DIR / "fixture"
TRAINER_DIR = HO552_DIR / "trainer"

_TOKEN = re.compile(r"[a-z0-9]+", re.I)


def _load_yaml(path: Path) -> Any:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


@lru_cache
def load_bundle() -> dict[str, Any]:
    meta = _load_yaml(FIXTURE_DIR / "meta.yaml")
    passages = {p["id"]: p for p in _load_yaml(FIXTURE_DIR / "passages.yaml")["passages"]}
    answers = {a["id"]: a for a in _load_yaml(FIXTURE_DIR / "answers.yaml")["answers"]}
    claims = list(_load_yaml(FIXTURE_DIR / "claims.yaml")["claims"])
    trusted = _load_yaml(FIXTURE_DIR / "trusted_reference.yaml")["references"]
    return {
        "meta": meta,
        "passages": passages,
        "answers": answers,
        "claims": claims,
        "trusted_reference": trusted,
    }


@lru_cache
def load_gold() -> dict[str, dict[str, str]]:
    data = _load_yaml(TRAINER_DIR / "gold_labels.yaml")
    return dict(data["labels"])


def claims_for_split(split: str) -> list[dict[str, Any]]:
    bundle = load_bundle()
    answers = bundle["answers"]
    out = []
    for claim in bundle["claims"]:
        ans = answers[claim["answer_id"]]
        if ans["split"] != split:
            continue
        passage_ids = list(ans["passage_ids"])
        passages = [bundle["passages"][pid] for pid in passage_ids]
        out.append(
            {
                **claim,
                "split": split,
                "question": ans["question"],
                "answer_text": ans["answer_text"],
                "passage_ids": passage_ids,
                "passages": passages,
                "passage_text": "\n\n".join(p["text"] for p in passages),
            }
        )
    return out


def tokens(text: str) -> set[str]:
    return {t.lower() for t in _TOKEN.findall(text or "")}


def overlap_score(claim_text: str, passage_text: str) -> float:
    """Fraction of claim tokens found in the passages (Solution overlap fallback)."""
    c = tokens(claim_text)
    if not c:
        return 0.0
    p = tokens(passage_text)
    return len(c & p) / float(len(c))


def judge_overlap(claims: list[dict[str, Any]], *, threshold: float) -> list[dict[str, Any]]:
    """Return Supported/Not supported rows; always labels judge_kind as word_overlap."""
    rows = []
    for claim in claims:
        score = overlap_score(claim["text"], claim["passage_text"])
        verdict = "Supported" if score >= threshold else "Not supported"
        rows.append(
            {
                "claim_id": claim["id"],
                "verdict": verdict,
                "score": round(score, 4),
                "threshold": threshold,
                "judge_kind": "word_overlap",
                "judge_version": f"overlap@{threshold}",
            }
        )
    return rows


def paste_column(rows: list[dict[str, Any]]) -> str:
    """One verdict per line, claim order — paste into Input A Judge column."""
    return "\n".join(f"{r['claim_id']}\t{r['verdict']}" for r in rows)


def scoring_rates(gold: dict[str, dict[str, str]] | None = None) -> dict[str, Any]:
    """Groundedness / unsupported / factual-error on the scoring split (gold labels)."""
    gold = gold or load_gold()
    scoring_ids = [c["id"] for c in claims_for_split("scoring")]
    labels = [gold[cid] for cid in scoring_ids]
    n = len(labels)
    supported = sum(1 for L in labels if L["supported"] == "Yes")
    incorrect = sum(1 for L in labels if L["correct"] == "Incorrect")
    grounded_wrong = sum(
        1 for L in labels if L["supported"] == "Yes" and L["correct"] == "Incorrect"
    )
    return {
        "n": n,
        "supported": supported,
        "unsupported": n - supported,
        "incorrect": incorrect,
        "groundedness_rate": supported / n if n else 0.0,
        "unsupported_claim_rate": (n - supported) / n if n else 0.0,
        "factual_error_rate": incorrect / n if n else 0.0,
        "grounded_but_wrong": grounded_wrong,
    }


def cohen_kappa(y_true: list[str], y_pred: list[str]) -> float:
    """Binary kappa for Supported / Not supported labels."""
    assert len(y_true) == len(y_pred)
    n = len(y_true)
    if n == 0:
        return 0.0
    labels = ("Supported", "Not supported")
    # Map Yes/No style if needed
    def norm(v: str) -> str:
        v = (v or "").strip()
        if v in {"Yes", "Supported"}:
            return "Supported"
        if v in {"No", "Not supported"}:
            return "Not supported"
        return v

    yt = [norm(v) for v in y_true]
    yp = [norm(v) for v in y_pred]
    agree = sum(a == b for a, b in zip(yt, yp)) / n
    p_true = {lab: yt.count(lab) / n for lab in labels}
    p_pred = {lab: yp.count(lab) / n for lab in labels}
    chance = sum(p_true[lab] * p_pred[lab] for lab in labels)
    if chance == 1:
        return 1.0
    return (agree - chance) / (1 - chance)


def precision_supported(y_true: list[str], y_pred: list[str]) -> tuple[float, int, int]:
    """Precision when judge says Supported; returns (precision, tp, pred_pos)."""
    def norm(v: str) -> str:
        v = (v or "").strip()
        if v in {"Yes", "Supported"}:
            return "Supported"
        return "Not supported" if v else v

    pairs = [(norm(t), norm(p)) for t, p in zip(y_true, y_pred)]
    pred_pos = [(t, p) for t, p in pairs if p == "Supported"]
    if not pred_pos:
        return 0.0, 0, 0
    tp = sum(1 for t, _ in pred_pos if t == "Supported")
    return tp / len(pred_pos), tp, len(pred_pos)


JUDGE_V1_PROMPT = """You label whether a claim is Supported by the passages only.

Rules:
- Use only the passages. Ignore outside knowledge.
- Answer Supported only if every part of the claim is stated in, or follows directly from, the passages.
- Answer Not supported otherwise.
- Reply with exactly one word: Supported or Not supported.
"""

JUDGE_V2_PROMPT = """You label whether a claim is Supported by the passages only.

Rules:
- Use only the passages. Ignore outside knowledge and the trusted policy reference.
- Answer Supported only if every part of the claim is stated in, or follows directly from, the passages.
- Answer Not supported if the claim adds a promise, number, time, action or conclusion the passages rule out.
- Answer Not supported if a passage says the opposite (cannot, never, is not guaranteed, does not, has no authority).
- Reply with exactly one word: Supported or Not supported.
"""
