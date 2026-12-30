"""Evaluation tools. Each is run(job, client, progress) -> result dict, where result
has a `summary` (headline numbers), `rows` (one entry per dataset row) and `columns`
(the order to show row fields in — the app stores results as JSONB, which reorders keys)."""

from __future__ import annotations

from evalrunner.tools import deepeval_eval, judge_check, promptfoo_eval, ragas_eval

TOOLS = {
    "judge-check": judge_check.run,
    "ragas": ragas_eval.run,
    "deepeval": deepeval_eval.run,
    "promptfoo": promptfoo_eval.run,
}
