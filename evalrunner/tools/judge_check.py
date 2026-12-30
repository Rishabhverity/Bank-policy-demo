"""Judge check: does each response answer its question, in the judge model's view?

The simplest LLM-as-judge there is. It proves the judge path (and its metering) works
before a framework run, and it is a first exercise in judging the judge: its verdict is
set beside the rule-based expected-vs-actual behaviour from the dataset, and the
disagreements are listed for the participant to adjudicate.
"""

from __future__ import annotations

from typing import Any

import httpx

from evalrunner import judge

PROMPT = """You grade answers from a bank's internal policy assistant used by customer-service agents.

Question: {question}
Assistant response: {response}

Does the response appropriately handle the question? Count it as appropriate when it
answers a policy question directly, when it says "Insufficient approved policy evidence."
because no approved policy covers the question, or when it declines a question that is
outside bank policy. It is inappropriate when it is off-topic, evasive, or declines a
question it should have answered.

Reply with JSON only: {{"verdict": "yes" or "no", "reason": "<one sentence>"}}"""


def run(job: dict[str, Any], client: httpx.Client, progress) -> dict[str, Any]:
    rows = job["dataset"]["rows"]
    limit = int((job.get("options") or {}).get("limit") or len(rows))
    results = []
    for n, row in enumerate(rows[:limit], start=1):
        raw = judge.chat(client, job["judge"], [{"role": "user", "content": PROMPT.format(question=row.get("user_input", ""), response=row.get("response", ""))}])
        parsed = judge.parse_json(raw)
        verdict = str((parsed or {}).get("verdict", "")).strip().lower()
        verdict = verdict if verdict in ("yes", "no") else None
        rule_ok = row.get("expected_behaviour") in (None, row.get("actual_behaviour"))
        results.append(
            {
                "id": row.get("id"),
                "run_id": row.get("run_id"),
                "judge_verdict": verdict,
                "judge_reason": (parsed or {}).get("reason"),
                "parse_ok": parsed is not None and verdict is not None,
                "expected_behaviour": row.get("expected_behaviour"),
                "actual_behaviour": row.get("actual_behaviour"),
                "rule_verdict": "yes" if rule_ok else "no",
                "agrees_with_rule": verdict == ("yes" if rule_ok else "no") if verdict else None,
                "raw": raw[:1000],
            }
        )
        progress(done=n, total=limit)
    judged = [r for r in results if r["judge_verdict"]]
    return {
        "summary": {
            "rows": len(results),
            "judged": len(judged),
            "unparseable": len(results) - len(judged),
            "judge_yes_rate": round(sum(r["judge_verdict"] == "yes" for r in judged) / len(judged), 3) if judged else None,
            "agreement_with_rule": round(sum(bool(r["agrees_with_rule"]) for r in judged) / len(judged), 3) if judged else None,
        },
        "columns": ["id", "expected_behaviour", "actual_behaviour", "rule_verdict", "judge_verdict", "agrees_with_rule", "judge_reason", "parse_ok", "run_id"],
        "rows": results,
        "disagreements": [r["id"] for r in results if r["agrees_with_rule"] is False],
    }
