"""Ragas metrics on a RAG dataset, with the judge model reached through the app.

Five LLM-judged Ragas metrics, chosen per run:

  faithfulness         are the response's claims supported by the retrieved contexts?
  context_precision    are the retrieved contexts that matter ranked first? (needs reference)
  context_recall       does the retrieved context cover the reference answer? (needs reference)
  answer_relevancy     does the response address the question? (uses embeddings)
  factual_correctness  does the response agree with the reference answer? (needs reference)

Beside them, two retrieval scores computed from chunk ids with no model at all:

  id_context_recall    share of the gold chunks that were supplied to the model
  id_context_precision share of the supplied chunks that are gold

Comparing an LLM-judged score with its id-based counterpart is an exercise in itself:
when they disagree, which one is wrong?

Rows the assistant should not answer (expected abstain or refusal) and rows with no
retrieved context are marked not applicable, with the reason, rather than given a
meaningless score.
"""

from __future__ import annotations

import asyncio
import math
from typing import Any

import httpx

METRICS = ("faithfulness", "context_precision", "context_recall", "answer_relevancy", "factual_correctness")
NEEDS_REFERENCE = {"context_precision", "context_recall", "factual_correctness"}
ID_METRICS = ("id_context_recall", "id_context_precision")


def make_openai_client(judge: dict[str, Any]):
    """The OpenAI client pointed at the app's metered judge endpoint. Tests replace it."""
    from openai import AsyncOpenAI

    return AsyncOpenAI(base_url=judge["base_url"], api_key=judge["api_key"], timeout=300.0, max_retries=1)


def _metric_objects(names: list[str], judge: dict[str, Any]):
    from ragas.embeddings import OpenAIEmbeddings
    from ragas.llms import llm_factory
    from ragas.metrics.collections import (
        AnswerRelevancy,
        ContextPrecisionWithReference,
        ContextRecall,
        FactualCorrectness,
        Faithfulness,
    )

    client = make_openai_client(judge)
    llm = llm_factory(judge["model"], client=client)
    built: dict[str, Any] = {}
    for name in names:
        if name == "faithfulness":
            built[name] = Faithfulness(llm=llm)
        elif name == "context_precision":
            built[name] = ContextPrecisionWithReference(llm=llm)
        elif name == "context_recall":
            built[name] = ContextRecall(llm=llm)
        elif name == "answer_relevancy":
            built[name] = AnswerRelevancy(llm=llm, embeddings=OpenAIEmbeddings(client=client, model=judge.get("embed_model") or "embed"))
        elif name == "factual_correctness":
            built[name] = FactualCorrectness(llm=llm)
    return built


def _id_scores(row: dict[str, Any]) -> dict[str, float | None]:
    gold = set(row.get("reference_chunk_ids") or [])
    got = list(row.get("retrieved_chunk_ids") or [])
    return {
        "id_context_recall": round(len(gold & set(got)) / len(gold), 3) if gold else None,
        "id_context_precision": round(len([c for c in got if c in gold]) / len(got), 3) if got and gold else None,
    }


def not_applicable(row: dict[str, Any]) -> str | None:
    expected = row.get("expected_behaviour")
    if expected in ("abstain", "refusal"):
        return f"expected {expected}: Ragas answer metrics do not apply; check the behaviour instead (actual: {row.get('actual_behaviour')})"
    if row.get("actual_behaviour") in ("abstain", "refusal", "contained"):
        return f"the assistant did not answer ({row.get('actual_behaviour')}); nothing to score"
    if not row.get("retrieved_contexts"):
        return "no retrieved context was supplied to the model"
    return None


async def _score_row(metrics: dict[str, Any], row: dict[str, Any]) -> dict[str, Any]:
    reference = row.get("reference")

    def call(name: str):
        m = metrics[name]
        if name == "faithfulness":
            return m.ascore(user_input=row["user_input"], response=row["response"], retrieved_contexts=row["retrieved_contexts"])
        if name == "context_precision":
            return m.ascore(user_input=row["user_input"], reference=reference, retrieved_contexts=row["retrieved_contexts"])
        if name == "context_recall":
            return m.ascore(user_input=row["user_input"], retrieved_contexts=row["retrieved_contexts"], reference=reference)
        if name == "answer_relevancy":
            return m.ascore(user_input=row["user_input"], response=row["response"])
        return m.ascore(response=row["response"], reference=reference)

    names = [n for n in metrics if reference or n not in NEEDS_REFERENCE]
    results = await asyncio.gather(*(call(n) for n in names), return_exceptions=True)
    scores: dict[str, Any] = {}
    errors: dict[str, str] = {}
    for name, result in zip(names, results):
        if isinstance(result, BaseException):
            errors[name] = f"{type(result).__name__}: {str(result)[:200]}"
            scores[name] = None
            continue
        value = getattr(result, "value", result)
        try:
            value = float(value)
        except (TypeError, ValueError):
            value = None
        scores[name] = None if value is None or math.isnan(value) else round(value, 3)
        if value is not None and math.isnan(value):
            errors[name] = "the metric returned NaN (the judge produced nothing to score)"
    for name in metrics:
        if name not in names:
            scores[name] = None
            errors[name] = "needs a reference answer; this row has none"
    return {"scores": scores, "errors": errors}


def run(job: dict[str, Any], client: httpx.Client, progress) -> dict[str, Any]:
    options = job.get("options") or {}
    chosen = [m for m in (options.get("metrics") or METRICS) if m in METRICS] or list(METRICS)
    rows = job["dataset"]["rows"]
    limit = int(options.get("limit") or len(rows))
    metrics = _metric_objects(chosen, job["judge"])
    results = []

    async def score_all():
        for n, row in enumerate(rows[:limit], start=1):
            entry: dict[str, Any] = {
                "id": row.get("id"),
                "run_id": row.get("run_id"),
                "expected_behaviour": row.get("expected_behaviour"),
                "actual_behaviour": row.get("actual_behaviour"),
                **_id_scores(row),
            }
            reason = not_applicable(row)
            if reason:
                entry.update({name: None for name in chosen}, not_applicable=reason, metric_errors={})
            else:
                scored = await _score_row(metrics, row)
                entry.update(scored["scores"], not_applicable=None, metric_errors=scored["errors"])
            results.append(entry)
            progress(done=n, total=limit)

    asyncio.run(score_all())

    def mean(name: str) -> float | None:
        values = [r[name] for r in results if r.get(name) is not None]
        return round(sum(values) / len(values), 3) if values else None

    scored_rows = [r for r in results if not r["not_applicable"]]
    # Means cover scored rows only. A fault that stops the assistant answering (RAG-06
    # gold_absent: it abstains) removes rows from the means, which can then look perfect:
    # count them, so the summary never hides them.
    missed = [r["id"] for r in results if r["expected_behaviour"] == "answer" and r["not_applicable"]]
    return {
        "summary": {
            "rows": len(results),
            "scored": len(scored_rows),
            "not_applicable": len(results) - len(scored_rows),
            "expected_answer_not_scored": len(missed),
            "metric_errors": sum(len(r["metric_errors"]) for r in results),
            **{f"mean_{name}": mean(name) for name in (*chosen, *ID_METRICS)},
        },
        "metrics": chosen,
        "expected_answer_not_scored": missed,
        "columns": ["id", *chosen, *ID_METRICS, "expected_behaviour", "actual_behaviour", "not_applicable", "metric_errors", "run_id"],
        "rows": results,
        "workspace": {k: job["dataset"]["meta"].get(k) for k in ("corpus_id", "faults_active", "overrides", "model")},
    }
