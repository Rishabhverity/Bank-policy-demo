# HO-5.5.2 — Groundedness scoring and judge calibration

Course materials for the 85-minute pair exercise. **No Lab defect pack** is required.

## What learners use

| Item | Path |
|---|---|
| Fixture (answers, claims, passages, trusted reference) | `fixture/` |
| Judge notebook | `notebooks/ho552_judge_learner.ipynb` |
| Input A CSV templates | `input_a/` |
| Overlap / paste helpers | `python -m app` via `app.genai.ho552` (also used by the notebook) |

**Trainer only (do not give to learners):** `trainer/gold_labels.yaml`

## Session flow

1. Open Input A templates (or the course Excel built from them).
2. Score Supported? independently (Rater A / B) using **passages only**.
3. Together: citation columns + Correct vs **trusted reference**.
4. Run the notebook (cells for judge v1 at overlap 0.5, then one revision to 0.8 / prompt v2).
5. Paste verdicts into Input A; read Agreement and Rates.
6. Write the admissibility decision (Solution guidance: triage OK; not a release gate / not correctness).

## Run the overlap judge from the shell

```bash
docker compose exec app python -c "from app.genai import ho552; \
rows=ho552.judge_overlap(ho552.claims_for_split('scoring'), threshold=0.5); \
print(ho552.paste_column(rows))"
```

With Ollama available, use the notebook LLM cells (`qwen2.5:7b`). Fallback results are always labeled `word_overlap`.

## Fixture checks

Scoring gold rates (Solution §3): groundedness 17/21, unsupported 4/21, factual-error 6/21, grounded-but-wrong 2 (A02-c1, A02-c2).
