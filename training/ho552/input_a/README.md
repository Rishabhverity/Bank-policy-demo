# Input A templates (CSV)

Build or paste into the course Excel workbook tabs:

| File | Maps to tab |
|---|---|
| `scoring_claims.csv` | Scoring (21 claims) |
| `validation_claims.csv` | Validation (9 claims) |
| `answers.csv` | Answers |
| `passages.csv` | Passages |
| `trusted_reference.csv` | Trusted reference |

Yellow / calculated columns in the real Excel (Agreement, Rates) are not fully reproduced here — use the course Input A sheet for kappa / precision formulas. Paste judge notebook output into `judge_v1` / `judge_v2` columns.

Regenerate claim CSVs from the fixture:

```bash
docker compose exec app python training/ho552/input_a/build_csvs.py
```
