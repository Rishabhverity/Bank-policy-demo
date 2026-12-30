"""Regenerate Input A CSV templates from the HO-5.5.2 fixture."""

from __future__ import annotations

import csv
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from app.genai import ho552  # noqa: E402

OUT = Path(__file__).resolve().parent


def _write(name: str, headers: list[str], rows: list[dict]) -> None:
    path = OUT / name
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=headers)
        writer.writeheader()
        for row in rows:
            writer.writerow({h: row.get(h, "") for h in headers})
    print(f"wrote {path.relative_to(ROOT)}")


def main() -> None:
    bundle = ho552.load_bundle()
    _write(
        "answers.csv",
        ["answer_id", "split", "question", "answer_text", "passage_ids"],
        [
            {
                "answer_id": a["id"],
                "split": a["split"],
                "question": a["question"].strip(),
                "answer_text": " ".join(a["answer_text"].split()),
                "passage_ids": "|".join(a["passage_ids"]),
            }
            for a in bundle["answers"].values()
        ],
    )
    _write(
        "passages.csv",
        ["passage_id", "policy_id", "version", "effective_from", "planted", "text"],
        [
            {
                "passage_id": p["id"],
                "policy_id": p["policy_id"],
                "version": p["version"],
                "effective_from": p.get("effective_from") or "",
                "planted": "yes" if p.get("planted") else "no",
                "text": " ".join(p["text"].split()),
            }
            for p in bundle["passages"].values()
        ],
    )
    _write(
        "trusted_reference.csv",
        ["policy_id", "version", "text"],
        [
            {
                "policy_id": r["policy_id"],
                "version": r["version"],
                "text": " ".join(r["text"].split()),
            }
            for r in bundle["trusted_reference"]
        ],
    )
    for split, name in (("scoring", "scoring_claims.csv"), ("validation", "validation_claims.csv")):
        _write(
            name,
            [
                "claim_id",
                "answer_id",
                "claim_text",
                "citation",
                "rater_a_supported",
                "rater_b_supported",
                "agreed_supported",
                "citation_correct",
                "citation_sufficient",
                "correct_vs_reference",
                "judge_v1",
                "judge_v2",
            ],
            [
                {
                    "claim_id": c["id"],
                    "answer_id": c["answer_id"],
                    "claim_text": c["text"],
                    "citation": c.get("citation") or "",
                    "rater_a_supported": "",
                    "rater_b_supported": "",
                    "agreed_supported": "",
                    "citation_correct": "",
                    "citation_sufficient": "",
                    "correct_vs_reference": "",
                    "judge_v1": "",
                    "judge_v2": "",
                }
                for c in ho552.claims_for_split(split)
            ],
        )


if __name__ == "__main__":
    main()
