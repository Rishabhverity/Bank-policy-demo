"""HO-5.5.2 learner judge script (same steps as the notebook).

Run from repo root:
  python training/ho552/notebooks/ho552_judge_learner.py
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from app.genai import ho552  # noqa: E402

OLLAMA_URL = os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434")
MODEL = os.environ.get("BP_LLM_MODEL", "qwen2.5:7b")


def ollama_available() -> bool:
    try:
        with urllib.request.urlopen(f"{OLLAMA_URL}/api/tags", timeout=2) as resp:
            return resp.status == 200
    except (urllib.error.URLError, TimeoutError, OSError):
        return False


def llm_judge(claims: list[dict], *, prompt: str, version: str) -> list[dict]:
    rows = []
    for claim in claims:
        body = {
            "model": MODEL,
            "stream": False,
            "prompt": (
                f"{prompt}\n\nPassages:\n{claim['passage_text']}\n\n"
                f"Claim:\n{claim['text']}\n\nLabel:"
            ),
            "options": {"temperature": 0},
        }
        req = urllib.request.Request(
            f"{OLLAMA_URL}/api/generate",
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=120) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        raw = (data.get("response") or "").strip()
        verdict = "Supported" if raw.lower().startswith("supported") else "Not supported"
        if "not supported" in raw.lower():
            verdict = "Not supported"
        rows.append(
            {
                "claim_id": claim["id"],
                "verdict": verdict,
                "judge_kind": "llm",
                "judge_version": version,
                "model": MODEL,
                "raw": raw,
            }
        )
    return rows


def main() -> None:
    scoring = ho552.claims_for_split("scoring")
    validation = ho552.claims_for_split("validation")

    print("=== Cell 1–3: Judge v1 (overlap threshold 0.5) ===")
    v1 = ho552.judge_overlap(scoring, threshold=0.5)
    print(f"judge_kind={v1[0]['judge_kind']} version={v1[0]['judge_version']}")
    print(ho552.paste_column(v1))

    print("\n=== Cell 4: Judge v2 revision (overlap threshold 0.8) — scoring ===")
    v2 = ho552.judge_overlap(scoring, threshold=0.8)
    print(f"judge_kind={v2[0]['judge_kind']} version={v2[0]['judge_version']}")
    print(ho552.paste_column(v2))

    print("\n=== Judge v2 — validation (do not tune on this set) ===")
    v2_val = ho552.judge_overlap(validation, threshold=0.8)
    print(ho552.paste_column(v2_val))

    if ollama_available():
        print(f"\n=== Optional LLM path ({MODEL}) ===")
        print("Running judge v1 prompt on scoring (may take a few minutes)…")
        llm_v1 = llm_judge(scoring, prompt=ho552.JUDGE_V1_PROMPT, version="llm-v1")
        print(ho552.paste_column(llm_v1))
        print("Running judge v2 prompt on scoring…")
        llm_v2 = llm_judge(scoring, prompt=ho552.JUDGE_V2_PROMPT, version="llm-v2")
        print(ho552.paste_column(llm_v2))
        print("Running judge v2 prompt on validation…")
        llm_val = llm_judge(validation, prompt=ho552.JUDGE_V2_PROMPT, version="llm-v2-val")
        print(ho552.paste_column(llm_val))
    else:
        print("\nOllama not reachable — using word_overlap only (labeled).")


if __name__ == "__main__":
    main()
