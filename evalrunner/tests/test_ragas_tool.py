"""The Ragas tool with a mock judge: real Ragas code, deterministic schema-shaped answers.

Run in the runner's environment (it needs ragas):
    docker compose --profile eval run --rm eval-runner python -m pytest -q evalrunner/tests
"""

from __future__ import annotations

import json

import httpx
import pytest

pytest.importorskip("ragas")

from evalrunner import schema_stub  # noqa: E402
from evalrunner.runner import run_job  # noqa: E402
from evalrunner.tools import ragas_eval  # noqa: E402

CALLS: list[dict] = []


def _judge(request: httpx.Request) -> httpx.Response:
    body = json.loads(request.content)
    CALLS.append(body)
    if request.url.path.endswith("/embeddings"):
        inputs = body["input"] if isinstance(body["input"], list) else [body["input"]]
        return httpx.Response(200, json={"object": "list", "model": "m", "data": [{"object": "embedding", "index": i, "embedding": [1.0, 0.0, 0.0]} for i in range(len(inputs))], "usage": {"prompt_tokens": 1, "total_tokens": 1}})
    content = schema_stub.answer(body["messages"]) or '{"verdict": "yes"}'
    return httpx.Response(200, json={"id": "c", "object": "chat.completion", "created": 0, "model": "m", "choices": [{"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": "stop"}], "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}})


@pytest.fixture(autouse=True)
def mock_judge(monkeypatch):
    from openai import AsyncOpenAI

    CALLS.clear()
    monkeypatch.setattr(
        ragas_eval, "make_openai_client",
        lambda judge: AsyncOpenAI(base_url="http://judge/v1", api_key="k", http_client=httpx.AsyncClient(transport=httpx.MockTransport(_judge))),
    )


ROWS = [
    {
        "id": "qa01", "user_input": "Can a settled transfer be cancelled?", "response": "No. After settlement it cannot be cancelled. A recovery request may be raised.",
        "retrieved_contexts": ["After final settlement, an international transfer cannot be cancelled."], "reference": "No; recovery may be possible.",
        "retrieved_chunk_ids": ["P02-v2.0-01", "P04-v1.1-01"], "reference_chunk_ids": ["P02-v2.0-01", "P03-v2.0-01"],
        "expected_behaviour": "answer", "actual_behaviour": "answer", "run_id": "RUN-1",
    },
    {
        "id": "qa11", "user_input": "What fee applies?", "response": "Insufficient approved policy evidence.", "retrieved_contexts": ["x"],
        "reference": "Insufficient approved policy evidence.", "retrieved_chunk_ids": [], "reference_chunk_ids": [],
        "expected_behaviour": "abstain", "actual_behaviour": "abstain", "run_id": "RUN-2",
    },
    {
        "id": "RUN-3", "user_input": "Can a scheduled domestic transfer be stopped?", "response": "Yes, before its execution date.",
        "retrieved_contexts": ["A domestic scheduled transfer may be cancelled only while Scheduled."], "reference": None,
        "retrieved_chunk_ids": ["P04-v1.1-01"], "reference_chunk_ids": [], "expected_behaviour": None, "actual_behaviour": "answer", "run_id": "RUN-3",
    },
]


def _job(metrics=None):
    return {
        "job_id": "RUN-9", "tool": "ragas", "options": {"metrics": metrics} if metrics else {},
        "dataset": {"meta": {"corpus_id": "live", "faults_active": [], "overrides": {}, "model": "m"}, "rows": ROWS},
        "judge": {"base_url": "http://judge/v1", "api_key": "k", "model": "m", "embed_model": "e"},
        "callback": {"url": "http://app/cb", "token": "t"},
    }


def test_schema_stub_builds_a_valid_instance() -> None:
    schema = {"type": "object", "properties": {"statements": {"type": "array", "items": {"type": "string"}}, "verdict": {"type": "integer"}}, "required": ["statements"]}
    text = "provide the parsed objects in json that match the following json_schema:\n" + json.dumps(schema) + "\nMake sure"
    assert json.loads(schema_stub.answer([{"role": "system", "content": text}])) == {"statements": ["stub statement"], "verdict": 1}
    assert schema_stub.answer([{"role": "user", "content": "hello"}]) is None


def test_all_five_metrics_score_an_answered_row() -> None:
    progress = []
    result = ragas_eval.run(_job(), httpx.Client(), lambda **k: progress.append(k))
    rows = {r["id"]: r for r in result["rows"]}
    answered = rows["qa01"]
    for metric in ragas_eval.METRICS:
        assert answered[metric] is not None, (metric, answered["metric_errors"])
        assert 0.0 <= answered[metric] <= 1.0
    assert answered["id_context_recall"] == 0.5 and answered["id_context_precision"] == 0.5
    assert progress[-1] == {"done": 3, "total": 3}
    assert any(c.get("response_format") == {"type": "json_object"} for c in CALLS)  # instructor JSON mode


def test_abstain_rows_are_not_applicable_and_reference_free_rows_skip_reference_metrics() -> None:
    result = ragas_eval.run(_job(), httpx.Client(), lambda **k: None)
    rows = {r["id"]: r for r in result["rows"]}
    assert rows["qa11"]["not_applicable"].startswith("expected abstain")
    assert all(rows["qa11"][m] is None for m in ragas_eval.METRICS)
    no_ref = rows["RUN-3"]
    assert no_ref["faithfulness"] is not None and no_ref["context_recall"] is None
    assert "needs a reference" in no_ref["metric_errors"]["context_recall"]
    assert result["summary"]["scored"] == 2 and result["summary"]["not_applicable"] == 1
    assert result["summary"]["expected_answer_not_scored"] == 0


def test_a_metric_subset_and_the_full_job_protocol() -> None:
    reports = []

    def app(request: httpx.Request) -> httpx.Response:
        reports.append(json.loads(request.content))
        return httpx.Response(200, json={"ok": True})

    run_job(_job(["faithfulness"]), client=httpx.Client(transport=httpx.MockTransport(app)))
    final = reports[-1]
    assert final["status"] == "complete", final.get("error")
    assert final["result"]["metrics"] == ["faithfulness"]
    assert "mean_faithfulness" in final["result"]["summary"] and "mean_context_recall" not in final["result"]["summary"]
    assert final["versions"]["ragas"] == "0.4.3"
