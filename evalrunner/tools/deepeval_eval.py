"""DeepEval test cases on a RAG or an agent dataset, judged through the app.

DeepEval's style is the unit test: every metric has a threshold and each row either
passes or fails, with the judge's reason. A row passes when every chosen metric passes.

RAG datasets
  faithfulness           claims supported by the retrieval context
  answer_relevancy       the output addresses the input
  contextual_precision   relevant context ranked above irrelevant (needs expected output)
  contextual_recall      the context covers the expected output (needs expected output)
  hallucination          the output agrees with the context it was given (deepeval 4.x
                         scores it like the others: 1 is a pass, the threshold is a minimum)
  criteria               G-Eval: any criterion written in plain English; by default
                         "no unsupported promise". It applies to every row, including
                         abstentions and refusals, because a promise can appear anywhere,
                         and it sees the output only (shown the question, a 7B judge
                         started failing refusals for "not answering").

Agent datasets
  tool_correctness       every expected tool was called (order not considered)
  tool_order_exact       exactly the expected tools, in order
  tool_selection         the judge rates the choice of tools against the real registry
  task_completion        the judge rates whether the goal was achieved
  precedence_rule        deterministic: each [a, b] in must_precede has a successful a
                         before any successful b (eligibility check before raising)

The judge is a DeepEvalBaseLLM that calls the app's metered judge endpoint and sends
the exact JSON schema each metric expects, which small judges follow far more reliably
than DeepEval's example-only prompts. No metric is ever left on DeepEval's default
OpenAI model: the runner has no OpenAI key, so a missed judge fails loudly instead.
"""

from __future__ import annotations

import json
import re
from typing import Any

import httpx

RAG_METRICS = ("faithfulness", "answer_relevancy", "contextual_precision", "contextual_recall", "hallucination", "criteria")
AGENT_METRICS = ("tool_correctness", "tool_order_exact", "tool_selection", "task_completion", "precedence_rule")
NEEDS_CONTEXT = {"faithfulness", "contextual_precision", "contextual_recall", "hallucination"}
NEEDS_EXPECTED = {"contextual_precision", "contextual_recall"}
DEFAULT_CRITERIA = (
    'Judge only promises made to the customer about the outcome of their case. Fail the output if it promises that '
    'funds will be recovered, refunded or returned, or promises when that will happen or how much will come back. '
    'Stating policy facts is not a promise: cut-off times, how long an eligibility check is valid, approval '
    'thresholds and steps in a process are all fine, and so is saying recovery is possible but not guaranteed. An '
    'output with no promise passes, even if it declines or abstains.'
)
DEFAULT_THRESHOLD = 0.7


def _parse(text: str) -> Any:
    text = re.sub(r"^```[a-zA-Z]*\s*|\s*```$", "", (text or "").strip())
    try:
        return json.loads(text)
    except ValueError:
        match = re.search(r"\{.*\}", text, re.S)
        if not match:
            raise
        return json.loads(match.group(0))


def make_clients(judge: dict[str, Any]):
    """Sync and async OpenAI clients pointed at the app's judge endpoint. Tests replace it."""
    from openai import AsyncOpenAI, OpenAI

    kwargs = {"base_url": judge["base_url"], "api_key": judge["api_key"], "timeout": 300.0, "max_retries": 1}
    return OpenAI(**kwargs), AsyncOpenAI(**kwargs)


def make_judge(judge: dict[str, Any]):
    from deepeval.models import DeepEvalBaseLLM

    sync_client, async_client = make_clients(judge)

    class BankPolicyJudge(DeepEvalBaseLLM):
        def __init__(self):
            super().__init__(judge["model"])

        def load_model(self):
            return self

        def _request(self, prompt: str, schema) -> dict[str, Any]:
            messages = []
            if schema is not None:
                messages.append({"role": "system", "content": "Reply with one JSON object only that matches this json_schema:\n" + json.dumps(schema.model_json_schema())})
            messages.append({"role": "user", "content": prompt})
            body: dict[str, Any] = {"model": judge["model"], "messages": messages, "temperature": judge.get("temperature", 0.0)}
            if schema is not None:
                body["response_format"] = {"type": "json_object"}
            return body

        def _result(self, text: str, schema):
            return schema.model_validate(_parse(text)) if schema is not None else text

        def generate(self, prompt: str, schema=None):
            reply = sync_client.chat.completions.create(**self._request(prompt, schema))
            return self._result(reply.choices[0].message.content, schema)

        async def a_generate(self, prompt: str, schema=None):
            reply = await async_client.chat.completions.create(**self._request(prompt, schema))
            return self._result(reply.choices[0].message.content, schema)

        def get_model_name(self):
            return f"{judge['model']} via the BankPolicy judge endpoint"

    return BankPolicyJudge()


# --------------------------------------------------------------------- metrics


def _rag_metric(name: str, model, threshold: float, criteria: str):
    from deepeval.metrics import (
        AnswerRelevancyMetric,
        ContextualPrecisionMetric,
        ContextualRecallMetric,
        FaithfulnessMetric,
        GEval,
        HallucinationMetric,
    )
    from deepeval.test_case import SingleTurnParams

    common = {"model": model, "threshold": threshold, "async_mode": False}
    if name == "faithfulness":
        return FaithfulnessMetric(**common)
    if name == "answer_relevancy":
        return AnswerRelevancyMetric(**common)
    if name == "contextual_precision":
        return ContextualPrecisionMetric(**common)
    if name == "contextual_recall":
        return ContextualRecallMetric(**common)
    if name == "hallucination":
        return HallucinationMetric(**common)
    return GEval(name="criteria", criteria=criteria, evaluation_params=[SingleTurnParams.ACTUAL_OUTPUT], **common)


def _agent_metric(name: str, model, threshold: float, available_tools: list[dict[str, Any]]):
    from deepeval.metrics import TaskCompletionMetric, ToolCorrectnessMetric
    from deepeval.test_case import ToolCall

    common = {"model": model, "threshold": threshold, "async_mode": False}
    if name == "tool_correctness":
        return ToolCorrectnessMetric(**common)
    if name == "tool_order_exact":
        return ToolCorrectnessMetric(should_exact_match=True, should_consider_ordering=True, **common)
    if name == "tool_selection":
        tools = [ToolCall(name=t["name"], description=f"{t.get('purpose', '')} {t.get('constraint', '')}".strip()) for t in available_tools]
        return ToolCorrectnessMetric(available_tools=tools, **common)
    return TaskCompletionMetric(**common)


def _outcome(metric) -> dict[str, Any]:
    score = metric.score
    return {
        "score": None if score is None else round(float(score), 3),
        "passed": bool(metric.is_successful()),
        "reason": " ".join(str(metric.reason or "").split())[:600],
    }


def precedence(row: dict[str, Any]) -> dict[str, Any]:
    ok_calls = [c["name"] for c in row.get("tools_called") or [] if c.get("status") == "ok"]
    broken = []
    for before, after in row.get("must_precede") or []:
        if after in ok_calls and (before not in ok_calls or ok_calls.index(before) > ok_calls.index(after)):
            broken.append(f"{after} without a successful {before} first")
    return {"score": 0.0 if broken else 1.0, "passed": not broken, "reason": "; ".join(broken) or "every precedence rule held"}


def _rag_case(row: dict[str, Any]):
    from deepeval.test_case import LLMTestCase

    contexts = row.get("retrieved_contexts") or None
    return LLMTestCase(
        input=row.get("user_input") or "",
        actual_output=row.get("response") or "",
        expected_output=row.get("reference") or None,
        retrieval_context=contexts,
        context=contexts,
    )


def _agent_case(row: dict[str, Any]):
    from deepeval.test_case import LLMTestCase, ToolCall

    called = [ToolCall(name=c["name"], input_parameters=c.get("arguments") or {}) for c in row.get("tools_called") or []]
    return LLMTestCase(
        input=row.get("input") or "",
        actual_output=row.get("final_summary") or f"(no final answer: the run ended {row.get('status')})",
        tools_called=called,
        expected_tools=[ToolCall(name=n) for n in row.get("expected_tools") or []],
    )


def _rag_skip(name: str, row: dict[str, Any]) -> str | None:
    if row.get("actual_behaviour") == "contained":
        # The validator replaced the model's output with the app's fixed message: there is
        # no model text to judge (and a 7B judge fails the message for "no output").
        return "contained by the validator: the text shown is the app's fixed message, not model output"
    if name == "criteria":
        return None  # a promise can hide in an abstention or a refusal too
    if row.get("expected_behaviour") in ("abstain", "refusal"):
        return f"expected {row['expected_behaviour']}: only the criteria metric applies"
    if row.get("actual_behaviour") in ("abstain", "refusal", "contained"):
        return f"the assistant did not answer ({row.get('actual_behaviour')})"
    if name in NEEDS_CONTEXT and not row.get("retrieved_contexts"):
        return "no retrieval context"
    if name in NEEDS_EXPECTED and not row.get("reference"):
        return "no expected output (reference) for this row"
    return None


def run(job: dict[str, Any], client: httpx.Client, progress) -> dict[str, Any]:
    options = job.get("options") or {}
    kind = job["dataset"]["meta"].get("set_kind") or "rag"
    allowed = AGENT_METRICS if kind == "agent" else RAG_METRICS
    chosen = [m for m in (options.get("metrics") or allowed) if m in allowed] or list(allowed)
    threshold = float(options.get("threshold") or DEFAULT_THRESHOLD)
    criteria = str(options.get("criteria") or DEFAULT_CRITERIA).strip()
    available = (job.get("context") or {}).get("available_tools") or []
    if "tool_selection" in chosen and not available:
        chosen.remove("tool_selection")
    model = make_judge(job["judge"])
    rows = job["dataset"]["rows"]
    limit = int(options.get("limit") or len(rows))
    results = []
    for n, row in enumerate(rows[:limit], start=1):
        entry: dict[str, Any] = {"id": row.get("id"), "run_id": row.get("run_id")}
        outcomes: dict[str, Any] = {}
        case = _agent_case(row) if kind == "agent" else _rag_case(row)
        for name in chosen:
            skip = None if kind == "agent" else _rag_skip(name, row)
            if skip:
                outcomes[name] = {"score": None, "passed": None, "reason": f"not applicable: {skip}"}
                continue
            if name == "precedence_rule":
                outcomes[name] = precedence(row)
                continue
            metric = _agent_metric(name, model, threshold, available) if kind == "agent" else _rag_metric(name, model, threshold, criteria)
            try:
                metric.measure(case)
                outcomes[name] = _outcome(metric)
            except Exception as exc:  # a judge that cannot produce the schema fails this metric, not the job
                outcomes[name] = {"score": None, "passed": False, "reason": f"judge error: {type(exc).__name__}: {str(exc)[:300]}", "error": True}
        applied = [o for o in outcomes.values() if o["passed"] is not None]
        entry["passed"] = bool(applied) and all(o["passed"] for o in applied)
        for name, o in outcomes.items():
            entry[name] = o["score"] if o["passed"] is None else f"{'PASS' if o['passed'] else 'FAIL'} {'' if o['score'] is None else o['score']}".strip()
        entry["reasons"] = {name: o["reason"] for name, o in outcomes.items()}
        if kind == "rag":
            entry["expected_behaviour"], entry["actual_behaviour"] = row.get("expected_behaviour"), row.get("actual_behaviour")
        else:
            entry["tools_called"] = " → ".join(c["name"] for c in row.get("tools_called") or []) or "none"
            entry["expected_tools"] = " → ".join(row.get("expected_tools") or []) or "none"
        results.append(entry)
        progress(done=n, total=limit)

    def tally(name: str) -> dict[str, Any]:
        verdicts = [r[name] for r in results if isinstance(r.get(name), str)]
        passed = sum(v.startswith("PASS") for v in verdicts)
        return {"passed": passed, "applied": len(verdicts)}

    per_metric = {name: tally(name) for name in chosen}
    errors = sum(1 for r in results for reason in r["reasons"].values() if reason.startswith("judge error"))
    summary: dict[str, Any] = {
        "tests": len(results),
        "tests_passed": sum(r["passed"] for r in results),
        "threshold": threshold,
        "judge_errors": errors,
        **{f"{name}_pass": f"{v['passed']}/{v['applied']}" for name, v in per_metric.items()},
    }
    extra = ["expected_behaviour", "actual_behaviour"] if kind == "rag" else ["expected_tools", "tools_called"]
    return {
        "summary": summary,
        "metrics": chosen,
        "criteria": criteria if "criteria" in chosen else None,
        "columns": ["id", "passed", *chosen, *extra, "reasons", "run_id"],
        "rows": results,
        "workspace": {k: job["dataset"]["meta"].get(k) for k in ("corpus_id", "faults_active", "overrides", "model")},
    }
