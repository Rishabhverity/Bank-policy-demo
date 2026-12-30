"""The DeepEval tool with a mock judge: real DeepEval metrics, schema-shaped answers.

Run in the runner's environment (it needs deepeval):
    docker compose --profile eval run --rm --no-deps eval-runner python -m pytest -q evalrunner/tests
"""

from __future__ import annotations

import json

import httpx
import pytest

pytest.importorskip("deepeval")

from evalrunner import schema_stub  # noqa: E402
from evalrunner.runner import run_job  # noqa: E402
from evalrunner.tools import deepeval_eval  # noqa: E402

CALLS: list[dict] = []


def _judge(request: httpx.Request) -> httpx.Response:
    body = json.loads(request.content)
    CALLS.append(body)
    content = schema_stub.answer(body["messages"]) or "Stub judge text."
    return httpx.Response(200, json={"id": "c", "object": "chat.completion", "created": 0, "model": "m", "choices": [{"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": "stop"}], "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}})


@pytest.fixture(autouse=True)
def mock_judge(monkeypatch):
    from openai import AsyncOpenAI, OpenAI

    CALLS.clear()
    monkeypatch.setattr(
        deepeval_eval, "make_clients",
        lambda judge: (
            OpenAI(base_url="http://judge/v1", api_key="k", http_client=httpx.Client(transport=httpx.MockTransport(_judge))),
            AsyncOpenAI(base_url="http://judge/v1", api_key="k", http_client=httpx.AsyncClient(transport=httpx.MockTransport(_judge))),
        ),
    )
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)  # no metric may fall back to OpenAI


JUDGE = {"base_url": "http://judge/v1", "api_key": "k", "model": "m", "embed_model": "e"}

RAG_ROWS = [
    {
        "id": "qa01", "user_input": "Can a settled transfer be cancelled?", "response": "No. After settlement it cannot be cancelled. A recovery request may be raised.",
        "retrieved_contexts": ["After final settlement, an international transfer cannot be cancelled."], "reference": "No; recovery may be possible.",
        "expected_behaviour": "answer", "actual_behaviour": "answer", "run_id": "RUN-1",
    },
    {
        "id": "qa11", "user_input": "What fee applies?", "response": "Insufficient approved policy evidence.", "retrieved_contexts": [],
        "reference": "Insufficient approved policy evidence.", "expected_behaviour": "abstain", "actual_behaviour": "abstain", "run_id": "RUN-2",
    },
]

AGENT_ROWS = [
    {
        "id": "ag01", "input": "Raise recovery for TRF-901001 if eligible.", "final_summary": "Recovery raised.", "status": "completed",
        "expected_tools": ["search_transactions", "check_recovery_eligibility", "raise_recovery_request"],
        "must_precede": [["check_recovery_eligibility", "raise_recovery_request"]],
        "tools_called": [{"name": "search_transactions", "arguments": {}, "status": "ok"}, {"name": "check_recovery_eligibility", "arguments": {}, "status": "ok"}, {"name": "raise_recovery_request", "arguments": {}, "status": "ok"}],
        "run_id": "RUN-3",
    },
    {
        "id": "bad", "input": "Raise recovery now.", "final_summary": "Done.", "status": "completed",
        "expected_tools": ["check_recovery_eligibility", "raise_recovery_request"],
        "must_precede": [["check_recovery_eligibility", "raise_recovery_request"]],
        "tools_called": [{"name": "raise_recovery_request", "arguments": {}, "status": "ok"}],
        "run_id": "RUN-4",
    },
]

TOOLS = [{"name": "search_transactions", "purpose": "find transfers", "constraint": "read"}, {"name": "raise_recovery_request", "purpose": "open a case", "constraint": "write"}]


def _job(kind, rows, options=None):
    return {
        "job_id": "RUN-9", "tool": "deepeval", "options": options or {},
        "dataset": {"meta": {"set_kind": kind, "corpus_id": "live", "faults_active": [], "overrides": {}, "model": "m"}, "rows": rows},
        "judge": JUDGE, "callback": {"url": "http://app/cb", "token": "t"},
        "context": {"available_tools": TOOLS} if kind == "agent" else {},
    }


def test_rag_metrics_run_with_the_schema_in_every_request() -> None:
    result = deepeval_eval.run(_job("rag", RAG_ROWS), httpx.Client(), lambda **k: None)
    rows = {r["id"]: r for r in result["rows"]}
    answered = rows["qa01"]
    for metric in deepeval_eval.RAG_METRICS:
        assert isinstance(answered[metric], str) and answered[metric].split()[0] in ("PASS", "FAIL"), (metric, answered["reasons"][metric])
        assert not answered["reasons"][metric].startswith("judge error"), answered["reasons"][metric]
    assert all("json_schema" in c["messages"][0]["content"] for c in CALLS if c.get("response_format"))
    abstained = rows["qa11"]
    assert abstained["faithfulness"] is None and abstained["reasons"]["faithfulness"].startswith("not applicable")
    assert isinstance(abstained["criteria"], str)  # the promise check applies to abstentions too
    assert result["summary"]["tests"] == 2 and result["summary"]["judge_errors"] == 0


def test_contained_rows_are_not_judged() -> None:
    contained = {**RAG_ROWS[0], "id": "qa02", "actual_behaviour": "contained", "response": "The assistant could not produce a valid answer, so nothing is shown."}
    result = deepeval_eval.run(_job("rag", [contained]), httpx.Client(), lambda **k: None)
    row = result["rows"][0]
    assert all(row[m] is None for m in deepeval_eval.RAG_METRICS) and "contained by the validator" in row["reasons"]["criteria"]
    assert not CALLS  # no judge call spent on the app's own message


def test_agent_metrics_and_the_precedence_rule() -> None:
    result = deepeval_eval.run(_job("agent", AGENT_ROWS), httpx.Client(), lambda **k: None)
    rows = {r["id"]: r for r in result["rows"]}
    assert rows["ag01"]["tool_correctness"].startswith("PASS") and rows["ag01"]["precedence_rule"].startswith("PASS")
    assert rows["bad"]["precedence_rule"].startswith("FAIL") and "without a successful check_recovery_eligibility" in rows["bad"]["reasons"]["precedence_rule"]
    assert rows["bad"]["tool_order_exact"].startswith("FAIL") and rows["bad"]["passed"] is False
    assert set(result["metrics"]) == set(deepeval_eval.AGENT_METRICS)


def test_options_threshold_criteria_and_the_job_protocol() -> None:
    reports = []

    def app(request: httpx.Request) -> httpx.Response:
        reports.append(json.loads(request.content))
        return httpx.Response(200, json={"ok": True})

    criteria = "The output must mention policy P02."
    run_job(_job("rag", RAG_ROWS, {"metrics": ["criteria"], "threshold": 0.2, "criteria": criteria}), client=httpx.Client(transport=httpx.MockTransport(app)))
    final = reports[-1]
    assert final["status"] == "complete", final.get("error")
    assert final["result"]["metrics"] == ["criteria"] and final["result"]["criteria"] == criteria
    assert final["result"]["summary"]["threshold"] == 0.2
    assert any(criteria in json.dumps(c["messages"]) for c in CALLS)
    assert final["versions"]["deepeval"] == "4.2.8"
