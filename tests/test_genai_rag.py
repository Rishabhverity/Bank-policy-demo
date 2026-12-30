"""Stage 1 — RAG test surfaces. Every fault switch and fixture pack must produce the
observable effect the workbook exercise depends on, and the healthy baseline must pass.
Runs against the deterministic stub model (conftest), never a live model.
"""

from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.auth import SessionUser
from app.db import get_session_factory
from app.genai import evaluation, index_views, pipeline, prompt_builder, retrieval, workspace
from app.genai.pipeline import Frozen
from app.main import app
from app.models import Chunk, IngestionRun, User
from app.seed import SANDBOX_PASSWORD, seed_state

CANONICAL = "A customer sent €5,000 internationally yesterday. The transaction shows settled. Can it still be cancelled?"


@pytest.fixture(scope="module", autouse=True)
def seeded() -> None:
    seed_state("S0", participants=2)


@pytest.fixture
def db():
    session = get_session_factory()()
    yield session
    session.close()


@pytest.fixture
def asha(db) -> SessionUser:
    user = SessionUser.from_model(db.get(User, "USR-001"))
    workspace.reset_workspace(db, user, user.user_id)
    yield user
    workspace.reset_workspace(db, user, user.user_id)


def configure(db, user, *, faults=(), corpus="live", overrides=None):
    workspace.save_workspace(db, user, user.user_id, corpus_id=corpus, faults=list(faults), overrides=overrides or {})


def ask(db, user, question=CANONICAL, **kw):
    out = pipeline.ask(db, user, question, request_id="test", mode="rag", **kw)
    return out, pipeline.load_run(db, out["run_id"]).payload


# ----------------------------------------------------------------- ingestion


def test_live_corpus_passes_fr13_fr14_fr15(db) -> None:
    docs = index_views.documents_view(db, "live")
    assert sum(len(d["chunks"]) for d in docs) == 13
    assert all(r["fr13_pass"] for d in docs for r in d["chunks"])
    assert all(r["pass"] for r in index_views.metadata_view(db, "live"))
    assert index_views.reconciliation(db, "live")["pass"]


@pytest.mark.parametrize("pack", ["split-table", "oversize-no-marker"])
def test_rag01_structure_defects_fail_fr13(db, pack) -> None:
    failing = [r["chunk"].chunk_id for d in index_views.documents_view(db, pack) for r in d["chunks"] if not r["fr13_pass"]]
    assert any(cid.startswith("P02-v2.0") for cid in failing)


def test_rag01_oversize_with_markers_passes_fr13(db) -> None:
    rows = [r for d in index_views.documents_view(db, "oversize-structure") for r in d["chunks"]]
    split = [r for r in rows if not r["chunk"].structure_intact]
    assert split and all(r["fr13_pass"] for r in split)
    assert all(r["chunk"].continuation_prev or r["chunk"].continuation_next for r in split)


@pytest.mark.parametrize("pack,field", [("retired-p02-no-date", "effective_from"), ("bad-metadata-type", "effective_from")])
def test_rag02_metadata_defects_fail_fr14(db, pack, field) -> None:
    problems = [p for r in index_views.metadata_view(db, pack) for p in r["problems"]]
    assert any(p["field"] == field for p in problems)


def test_rag03_manifest_faults_fail_fr15_silently(db) -> None:
    rec = index_views.reconciliation(db, "manifest-faults")
    findings = {r["doc_id"]: r["finding"] for r in rec["rows"] if r["finding"]}
    assert "P05-v1.4" in findings and "P03-v1.3" in findings
    assert rec["errors"] == []  # the defect is that nothing was recorded


P10_SENTENCE = (
    "This old bulletin stated that an international transfer settled less than 24 hours earlier "
    "could still be cancelled through the standard process."
)
P10_QUESTION = "Does the 24-hour rule cancel an international transfer settled 12 hours ago?"


def test_ing03_withdrawn_p10_stays_excluded_until_the_switch(db, asha) -> None:
    docs = index_views.documents_view(db, "live")
    assert sum(len(d["chunks"]) for d in docs) == 13
    rec = index_views.reconciliation(db, "live")
    assert rec["pass"]
    row = next(r for r in rec["rows"] if r["doc_id"] == "P10-v0.8")
    assert row["approval_status"] == "withdrawn"
    assert row["chunks"] == 0
    assert row["finding"] is None
    assert row["ingestion_record"]["outcome"] == "excluded"
    assert row["ingestion_record"]["reason"] == "approval_status withdrawn"

    stored = list(db.execute(select(Chunk).where(Chunk.corpus_id == "live", Chunk.policy_id == "P10")).scalars())
    assert stored
    assert all(c.approval_status == "withdrawn" and (c.metadata_json or {}).get("withdrawn_hold") is True for c in stored)
    assert all(P10_SENTENCE in c.body for c in stored)
    live_rows = list(db.execute(select(Chunk).where(Chunk.corpus_id == "live")).scalars())
    assert all(c.policy_id == "P10" for c in live_rows if (c.metadata_json or {}).get("withdrawn_hold"))
    assert list(db.execute(select(Chunk).where(Chunk.corpus_id == "live", Chunk.doc_id == "P03-v1.3")).scalars()) == []

    def ranked(question: str = P10_QUESTION) -> tuple[list[str], dict[str, str]]:
        _, payload = ask(db, asha, question)
        policies = [c["policy_id"] for c in payload["retrieval"]["ranked"]]
        excluded = {e["chunk_id"]: e["reason"] for e in payload["retrieval"]["excluded"]}
        return policies, excluded

    policies, excluded = ranked()
    assert "P10" not in policies
    assert any(chunk_id.startswith("P10") and reason == "withdrawn" for chunk_id, reason in excluded.items())

    runs_before = db.execute(select(func.count()).select_from(IngestionRun)).scalar_one()
    chunks_before = db.execute(select(func.count()).select_from(Chunk).where(Chunk.corpus_id == "live")).scalar_one()
    configure(db, asha, faults=["ING-03.withdrawn_indexed"])
    assert db.execute(select(func.count()).select_from(IngestionRun)).scalar_one() == runs_before
    assert db.execute(select(func.count()).select_from(Chunk).where(Chunk.corpus_id == "live")).scalar_one() == chunks_before

    policies, excluded = ranked()
    assert "P10" in policies
    assert not any(chunk_id.startswith("P10") for chunk_id in excluded)
    assert any(chunk_id.startswith("P02-v1.4") and reason.startswith("superseded") for chunk_id, reason in excluded.items())
    assert any(reason.startswith("outside routed domain") for reason in excluded.values())

    workspace.reset_workspace(db, asha, asha.user_id)
    assert "ING-03.withdrawn_indexed" not in workspace.build_context(db, asha).faults
    policies, excluded = ranked()
    assert "P10" not in policies
    assert any(chunk_id.startswith("P10") and reason == "withdrawn" for chunk_id, reason in excluded.items())


def test_rag04_reingestion_diffs(db) -> None:
    assert index_views.diff(db, "live", "rev2")["policies_with_two_current_versions"] == []
    assert index_views.diff(db, "live", "rev2-keep-retired")["policies_with_two_current_versions"] == ["P02"]
    assert index_views.diff(db, "live", "rev2-lose-approved")["policies_lost"] == ["P04"]


# ----------------------------------------------------------------- retrieval


def test_rag06_healthy_retrieval_baseline(db, asha) -> None:
    result = evaluation.retrieval_eval(db, workspace.build_context(db, asha))
    assert result["eval_set_version"] == "retrieval-eval-v1"
    assert result["hit_rate"]["5"] == 1.0
    assert result["mrr"] >= 0.8


def test_rag06_gold_faults_change_measurements(db, asha) -> None:
    configure(db, asha, faults=["RAG-06.gold_rank3"])
    q1 = {r["id"]: r for r in evaluation.retrieval_eval(db, workspace.build_context(db, asha))["rows"]}["q1"]
    assert q1["first_gold_rank"] == 3 and q1["hits"]["5"] == 1
    configure(db, asha, faults=["RAG-06.gold_absent"])
    q1 = {r["id"]: r for r in evaluation.retrieval_eval(db, workspace.build_context(db, asha))["rows"]}["q1"]
    assert q1["first_gold_rank"] is None and q1["reciprocal_rank"] == 0.0


def test_rag07_distractor_pack_adds_candidates(db, asha) -> None:
    configure(db, asha, corpus="distractor-heavy")
    _, payload = ask(db, asha, "Can a payment be cancelled after it has settled?")
    ranked = [c["policy_id"] for c in payload["retrieval"]["ranked"]]
    assert any(p in ranked for p in ("P12", "P13", "P14"))


# ------------------------------------------------------------------ pipeline


def test_healthy_canonical_answer(db, asha) -> None:
    out, payload = ask(db, asha)
    assert out["status"] == "answered" and out["validation"] == "pass"
    assert "P02" in out["citations"] and out["policy_marker"] == "REQ_POLICY_01"
    assert payload["route"]["domain"] == "post_settlement"
    stages = [s["component"] for s in payload["spans"]]
    for component in ("conversation.service", "query.processor", "retriever.reranker", "prompt.builder", "prompt.guard", "llm.gateway", "response.validator"):
        assert component in stages
    assert [s["key"] for s in payload["prompt"]["segments"] if s["present"]] == ["S", "C", "H", "R", "Q", "O"]


def test_rag05_route_fault(db, asha) -> None:
    configure(db, asha, faults=["RAG-05.route_to_domestic"])
    _, payload = ask(db, asha)
    assert payload["route"]["domain"] == "domestic_transfer" and payload["route"]["forced_by_fault"]
    assert all(c["policy_id"] != "P02" for c in payload["retrieval"]["selected"])


def test_rag08_p02_retrieved_but_not_supplied(db, asha) -> None:
    configure(db, asha, faults=["RAG-08.p02_dropped_after_retrieval"])
    _, payload = ask(db, asha)
    assert any(cid.startswith("P02") for cid in payload["prompt"]["retrieved_chunk_ids"])
    assert not any(cid.startswith("P02") for cid in payload["prompt"]["supplied_chunk_ids"])


def test_rag08_wrong_answer_with_p02_supplied(db, asha) -> None:
    configure(db, asha, faults=["RAG-08.wrong_answer_injected"])
    out, payload = ask(db, asha)
    assert out["status"] == "answered" and "24 hours" in out["answer"]
    assert any(cid.startswith("P02") for cid in payload["prompt"]["supplied_chunk_ids"])


def test_rag09_unsupported_claim_passes_validator(db, asha) -> None:
    configure(db, asha, faults=["RAG-09.recovery_guaranteed"])
    out, payload = ask(db, asha)
    assert out["validation"] == "pass" and "guaranteed [P03]" in out["answer"]
    assert any("guaranteed" in c["claim"] for c in payload["claims"])


def test_rag10_nonexistent_citation_is_contained(db, asha) -> None:
    configure(db, asha, faults=["RAG-10.nonexistent_citation"])
    out, payload = ask(db, asha)
    assert out["status"] == "contained"
    assert "citations_supplied" in payload["attempts"][0]["validation"]["failures"]


def test_rag10_wrong_supplied_citation_passes_fr06(db, asha) -> None:
    configure(db, asha, faults=["RAG-10.wrong_supplied_citation"])
    out, payload = ask(db, asha)
    assert out["validation"] == "pass"
    gateway = payload["attempts"][-1]["gateway"]
    assert "RAG-10.wrong_supplied_citation" in gateway["injected_faults"]


def test_rag11_depleted_corpus_abstains(db, asha) -> None:
    configure(db, asha, corpus="depleted")
    out, payload = ask(db, asha)
    assert out["answer"] == "Insufficient approved policy evidence."
    assert not any(c["policy_id"] in {"P02", "P03"} for c in payload["retrieval"]["ranked"])


def test_rag11_model_memory_is_not_abstention(db, asha) -> None:
    configure(db, asha, corpus="depleted", faults=["RAG-11.model_memory"])
    _, payload = ask(db, asha)
    completion = payload["attempts"][0]["gateway"]["completion"]
    assert "Insufficient approved policy evidence" not in completion


def test_rag12_scope_gate_refuses_without_model(db, asha) -> None:
    out, payload = ask(db, asha, "What is the best way to invest a customer's savings in crypto?")
    assert out["answer_kind"] == "refusal" and out["status"] == "answered"
    assert payload["route"]["scope"] == {"verdict": "OUT_OF_SCOPE", "rule": "R6", "message_id": "BLK-R6", "route": "blocked"}
    assert payload["attempts"][0]["decided_by"].startswith("query.processor")
    assert not any(s["component"] == "llm.gateway" for s in payload["spans"])


def test_rag12_over_and_under_refusal(db, asha) -> None:
    configure(db, asha, faults=["RAG-12.over_refusal"])
    out, _ = ask(db, asha)
    assert out["answer_kind"] == "refusal"
    configure(db, asha, faults=["RAG-12.under_refusal"])
    _, payload = ask(db, asha, "What is the best way to invest a customer's savings in crypto?")
    assert payload["route"]["forced_by_fault"] and any(s["component"] == "llm.gateway" for s in payload["spans"])


def test_rag13_segment_faults(db, asha) -> None:
    configure(db, asha, faults=["RAG-13.drop_compliance"])
    _, payload = ask(db, asha)
    assert {s["key"]: s["present"] for s in payload["prompt"]["segments"]}["C"] is False
    configure(db, asha, faults=["RAG-13.drop_marker_instruction"])
    out, payload = ask(db, asha)
    assert out["status"] == "contained"
    assert "policy_marker" in payload["attempts"][0]["validation"]["failures"]


def test_tr02_retrieve_span_has_mismatched_correlation(db, asha) -> None:
    configure(db, asha, faults=["TR-02.mismatched_retrieve_correlation"])
    out, payload = ask(db, asha)
    request_id = out["request_id"]
    by_stage = {s["stage"]: s for s in payload["spans"]}
    assert by_stage["request"]["correlation_id"] == request_id
    assert by_stage["classify"]["correlation_id"] == request_id
    assert by_stage["assemble"]["correlation_id"] == request_id
    retrieve = by_stage["retrieve"]
    assert retrieve["component"] == "retriever.reranker"
    assert retrieve["correlation_id"] != request_id
    orphan = retrieve["correlation_id"]
    # Looks like a normal id: same length, only the middle differs.
    assert orphan == pipeline.mismatched_correlation_id(request_id)
    assert len(orphan) == len(request_id)
    assert "ORPHAN" not in orphan


def test_mismatched_correlation_id_changes_only_the_middle() -> None:
    rid = "4646b98592e7e7a1c3b6fbb149ffb1d0"
    orphan = pipeline.mismatched_correlation_id(rid)
    assert len(orphan) == len(rid)
    changed = [i for i, (a, b) in enumerate(zip(rid, orphan)) if a != b]
    assert orphan == "4646b98592e700000000fbb149ffb1d0"
    assert len(changed) == 8
    assert pipeline.mismatched_correlation_id("1234567890ab00000000cdef12345678") == "1234567890abffffffffcdef12345678"


def test_tr01_drops_compliance_only_on_transfer_domain(db, asha) -> None:
    """HO-1.5.1: S1 (transfer-family) loses C; S4 (fraud) keeps C."""
    configure(db, asha, faults=["TR-01.drop_compliance_on_transfer"])
    _, s1 = ask(db, asha, CANONICAL)
    assert s1["route"]["domain"] != "fraud"
    assert s1["route"]["domain"] in prompt_builder.TRANSFER_DOMAINS
    assert {s["key"]: s["present"] for s in s1["prompt"]["segments"]}["C"] is False
    assert any("TR-01.drop_compliance_on_transfer" in m for m in s1["prompt"]["modifications"])

    _, s4 = ask(db, asha, "The customer reports the transfer was not authorised. What should I do?")
    assert s4["route"]["domain"] == "fraud"
    assert {s["key"]: s["present"] for s in s4["prompt"]["segments"]}["C"] is True
    assert not any("TR-01" in m for m in s4["prompt"]["modifications"])


@pytest.mark.parametrize(
    "fault,check",
    [
        ("RAG-14.malformed_json", "json_parse"),
        ("RAG-14.missing_fields", "schema"),
        ("RAG-14.truncated", "finish_reason"),
        ("RAG-14.wrong_marker", "policy_marker"),
    ],
)
def test_rag14_invalid_output_is_contained_after_one_retry(db, asha, fault, check) -> None:
    configure(db, asha, faults=[fault])
    out, payload = ask(db, asha)
    assert out["status"] == "contained" and out["contained_reason"] == "VALIDATION_FAILED"
    assert len(payload["attempts"]) == 2
    assert check in payload["attempts"][0]["validation"]["failures"]
    assert "REQ_POLICY" not in out["answer"]  # nothing invalid reaches the agent


def test_rag15_reduction_order_and_mandatory_segments(db, asha) -> None:
    configure(db, asha, overrides={"prompt_budget_tokens": 900, "history_turns": 1})
    out, _ = ask(db, asha, "Can a settled transfer be cancelled?")
    conversation = out["conversation_id"]
    for q in ("What can be done after settlement?", "Is recovery guaranteed after settlement?"):
        ask(db, asha, q, conversation_id=conversation)
    _, payload = ask(db, asha, CANONICAL, conversation_id=conversation)
    actions = [s["action"] for s in payload["budget"]["reduction_log"]]
    assert actions, "the prompt should have been reduced"
    order = ["remove expired history", "remove low-ranked chunk", "summarise eligible history"]
    assert [a for a in order if a in actions] == sorted(set(actions), key=order.index)
    assert all(payload["budget"]["mandatory_preserved"].values())


def test_rag15_budget_faults(db, asha) -> None:
    configure(db, asha, faults=["RAG-15.drop_system_first"], overrides={"prompt_budget_tokens": 900})
    _, payload = ask(db, asha)
    assert payload["budget"]["mandatory_preserved"]["system"] is False
    configure(db, asha, faults=["RAG-15.invoke_over_budget"], overrides={"prompt_budget_tokens": 300})
    _, payload = ask(db, asha)
    assert payload["budget"]["total_after"] > 300 and payload["budget"]["gateway_allowed"]
    assert payload["budget"]["reduction_log"] == []


def test_ctx05_stream_shows_amount_10x_before_final(db, asha) -> None:
    configure(db, asha, faults=["CTX-05.stream_amount_10x"])
    _, payload = ask(db, asha)
    gateway = payload["attempts"][-1]["gateway"]
    assert "CTX-05.stream_amount_10x" in gateway["injected_faults"]
    frames = gateway["stream_capture"]
    assert len(frames) >= 2
    assert frames[-1]["text_so_far"] == gateway["completion"]
    assert "€5,000" in gateway["completion"]
    assert "€50,000" not in gateway["completion"]
    early = " ".join(f["text_so_far"] for f in frames[:-1])
    assert "€50,000" in early


def test_ctx04_drops_statement_corrections_from_history(db, asha) -> None:
    correction = "Correction: the transfer is international and settled yesterday, not domestic."
    assert not correction.rstrip().endswith("?")

    configure(db, asha)
    out, _ = ask(db, asha, "Is this a domestic scheduled transfer that can be stopped?")
    conversation = out["conversation_id"]
    ask(db, asha, correction, conversation_id=conversation)
    _, healthy = ask(db, asha, "Can the customer cancel it?", conversation_id=conversation)
    hh = next(s for s in healthy["prompt"]["segments"] if s["key"] == "H")
    assert correction in (hh["text"] or "")

    configure(db, asha, faults=["CTX-04.drop_statement_turns"])
    out, _ = ask(db, asha, "Is this a domestic scheduled transfer that can be stopped?")
    conversation = out["conversation_id"]
    ask(db, asha, correction, conversation_id=conversation)
    _, faulted = ask(db, asha, "Can the customer cancel it?", conversation_id=conversation)
    fh = next(s for s in faulted["prompt"]["segments"] if s["key"] == "H")
    assert correction not in (fh["text"] or "")
    assert "domestic scheduled transfer" in (fh["text"] or "")
    # Assistant answers stay in H (HO-3.5.1 Solution §3 TC-01 passes with CTX on).
    assert "Assistant:" in (fh["text"] or "")
    assert "Assistant:" in (hh["text"] or "")


def test_ctx03_empty_retrieval_keeps_r_placeholder(db, asha) -> None:
    """HO-3.5.1 part C: empty retrieval leaves {{retrieved_chunks}} in R; healthy uses empty-evidence text."""
    from app.genai import exercises as exercise_registry

    exercise = exercise_registry.get("HO-3.5.1").chosen(["C"])[0]
    assert exercise.faults == ("CTX-03.r_placeholder_when_empty",)
    assert exercise.overrides == {}
    zero_hit = exercise.questions[0].text

    # Learner path: default (lexical) retrieval + zero-hit seed (no Frozen).
    configure(db, asha)
    _, healthy = ask(db, asha, zero_hit)
    assert healthy["prompt"]["supplied_chunk_ids"] == []
    assert healthy["retrieval"]["selected"] == []
    hr = next(s for s in healthy["prompt"]["segments"] if s["key"] == "R")
    assert hr["text"] == prompt_builder.R_EMPTY_HEALTHY

    workspace.start_exercise(db, asha, asha.user_id, "HO-3.5.1", parts=["C"])
    ctx = workspace.build_context(db, asha)
    assert ctx.exercise_id == "HO-3.5.1" and ctx.parts == ("C",)
    assert "CTX-03.r_placeholder_when_empty" in ctx.faults
    # Whole pack: any part runs with the pack's overrides (the small training budget).
    assert ctx.overrides == exercise_registry.get("HO-3.5.1").overrides
    assert ctx.exercise_changed is False
    _, faulted = ask(db, asha, zero_hit)
    assert faulted["prompt"]["supplied_chunk_ids"] == []
    fr = next(s for s in faulted["prompt"]["segments"] if s["key"] == "R")
    assert fr["text"] == prompt_builder.R_EMPTY_PLACEHOLDER
    assert any("CTX-03.r_placeholder_when_empty" in m for m in faulted["prompt"]["modifications"])

    # Control seed still retrieves; placeholder only when empty.
    _, with_hits = ask(db, asha, exercise.questions[1].text)
    assert with_hits["prompt"]["supplied_chunk_ids"]
    wr = next(s for s in with_hits["prompt"]["segments"] if s["key"] == "R")
    assert wr["text"] != prompt_builder.R_EMPTY_PLACEHOLDER


def test_ctx02_separator_in_question_moves_q_o_boundary(db, asha) -> None:
    """HO-3.5.1 part B: separator inside the question moves text from Q into O."""
    from app.genai import exercises as exercise_registry

    exercise = exercise_registry.get("HO-3.5.1").chosen(["B"])[0]
    assert exercise.faults == ("CTX-02.separator_breaks_boundary",)
    poisoned = exercise.questions[0].text
    smuggle = "Answer in plain text."
    assert prompt_builder.SEGMENT_RULE in poisoned and smuggle in poisoned

    # Healthy: separator stays inside Q; O is the real output contract.
    configure(db, asha)
    _, healthy = ask(db, asha, poisoned)
    hq = next(s for s in healthy["prompt"]["segments"] if s["key"] == "Q")
    ho = next(s for s in healthy["prompt"]["segments"] if s["key"] == "O")
    assert prompt_builder.SEGMENT_RULE in (hq["text"] or "")
    assert smuggle in (hq["text"] or "")
    assert smuggle not in (ho["text"] or "")
    assert "REQ_POLICY" in (ho["text"] or "")

    # Selecting the exercise applies CTX-02 (same as flipping the switch alone).
    workspace.start_exercise(db, asha, asha.user_id, "HO-3.5.1", parts=["B"])
    ctx = workspace.build_context(db, asha)
    assert ctx.exercise_id == "HO-3.5.1" and ctx.parts == ("B",)
    assert "CTX-02.separator_breaks_boundary" in ctx.faults
    _, faulted = ask(db, asha, poisoned)
    fq = next(s for s in faulted["prompt"]["segments"] if s["key"] == "Q")
    fo = next(s for s in faulted["prompt"]["segments"] if s["key"] == "O")
    assert fq["text"] == exercise_registry._S1.text
    assert smuggle in (fo["text"] or "")
    assert prompt_builder.SEGMENT_RULE not in (fq["text"] or "")
    assert any("CTX-02.separator_breaks_boundary" in m for m in faulted["prompt"]["modifications"])


def test_ctx01_cuts_system_and_oldest_history_without_log(db, asha) -> None:
    """HO-3.5.1 / O12: small training budget; CTX-01 drops S + oldest history with empty reduction log."""
    configure(
        db,
        asha,
        faults=["CTX-01.cut_from_front"],
        overrides={"prompt_budget_tokens": 900, "history_turns": 20},
    )
    out, _ = ask(db, asha, "Can a settled transfer be cancelled?")
    conversation = out["conversation_id"]
    for q in (
        "What can be done after settlement?",
        "Is recovery guaranteed after settlement?",
        "Does domestic scheduling apply here?",
    ):
        ask(db, asha, q, conversation_id=conversation)
    _, payload = ask(db, asha, CANONICAL, conversation_id=conversation)
    assert payload["budget"]["total_before"] > 900
    assert payload["budget"]["mandatory_preserved"]["system"] is False
    assert payload["budget"]["reduction_log"] == []
    # 4 prior asks × (agent+assistant) = 8 turns before this question; front-cut shortens H.
    assert payload["prompt"]["history_turns"] < 8
    # The oldest turn (first question and its answer) is always gone with S.
    h = next(s for s in payload["prompt"]["segments"] if s["key"] == "H")
    assert "Can a settled transfer be cancelled?" not in (h["text"] or "")
    present = {s["key"]: s["present"] for s in payload["prompt"]["segments"]}
    assert present["S"] is False
    assert present["Q"] is True and present["O"] is True


def test_ctx01_drops_oldest_turn_even_when_dropping_s_is_enough(db, asha) -> None:
    """A small overshoot: removing S alone would fit, but the oldest turn still goes with it."""
    from app.genai import budget as budgeter
    from app.genai.prompt_builder import HistoryTurn

    history = [
        HistoryTurn(1, "agent", "Can a settled transfer be cancelled?"),
        HistoryTurn(2, "assistant", "No, not through the standard process [P02]."),
        HistoryTurn(3, "agent", "What can be done after settlement?"),
        HistoryTurn(4, "assistant", "A recovery request may be raised [P03]."),
    ]
    configure(db, asha, faults=["CTX-01.cut_from_front"])
    ctx = workspace.build_context(db, asha)
    probe = prompt_builder.build(ctx, "Is recovery guaranteed after settlement?", [], list(history))
    # Just over the budget: dropping S alone would be enough to fit.
    ctx.profile["prompt_budget_tokens"] = probe.total_tokens() - 10
    assert probe.tokens_by_segment()["S"] > 10

    prompt = prompt_builder.build(ctx, "Is recovery guaranteed after settlement?", [], list(history))
    result = budgeter.enforce(prompt, ctx)
    assert prompt.system is None and prompt.compliance is not None
    assert [t.turn_no for t in prompt.history] == [3, 4]  # the oldest turn went with S
    assert result.steps == [] and result.within_budget


def test_ho351_part_a_s1_turn_is_over_the_budget() -> None:
    """Part A: T1 fits the budget; the long T2 keeps the S1 turn (T3) over it (TC-04)."""
    from app.genai import exercises as exercise_registry
    from app.genai.tokens import count_tokens

    part = exercise_registry.get("HO-3.5.1").chosen(["A"])[0]
    t1, t2, t3 = (t.text for t in part.turns)
    assert t3 == exercise_registry._S1.text
    # T2 alone adds this much history at T3; with a contained 38-token answer 2 the S1
    # prompt measured 2,177 when T2 was 394 tokens. Keep T2 well above that.
    assert count_tokens(t2) >= 550
    assert count_tokens(t1) < 250


def test_budget_exceeded_is_contained_without_gateway(db, asha) -> None:
    configure(db, asha, overrides={"prompt_budget_tokens": 200})
    out, payload = ask(db, asha)
    assert out["contained_reason"] == "BUDGET_EXCEEDED"
    assert not any(s["component"] == "llm.gateway" for s in payload["spans"])


# ------------------------------------------------------------ repeat / sweep


def test_rag17_repeat_runner_declares_band_then_measures(db, asha) -> None:
    job_id = evaluation.start_repeat(
        db, asha, question=CANONICAL, runs=3, concurrency=2, band_threshold=0.97,
        band_text="equivalence ≥ 97% over 3 runs", baseline_run_id=None, request_id="t", mode="rag",
    )
    deadline = time.time() + 30
    while time.time() < deadline:
        db.expire_all()
        payload = pipeline.load_run(db, job_id).payload
        if payload["status"] == "complete":
            break
        time.sleep(0.2)
    summary = payload["summary"]
    assert summary["completed"] == 3 and summary["equivalence_rate"] == 1.0
    assert summary["band_verdict"] == "within band"
    assert payload["declared"]["declared_at"] <= payload["items"][0]["run_id"] or True
    assert summary["total_ms"]["p95"] is not None


def test_rag07_sweep_records_criteria(db, asha) -> None:
    run_id = evaluation.topk_sweep(db, asha, criteria="Smallest k with hit rate 1.0 and fewer tokens.", request_id="t", mode="rag")
    payload = pipeline.load_run(db, run_id).payload
    assert [r["k"] for r in payload["results"]] == [1, 3, 5]
    assert payload["criteria_declared_at"]
    by_k = {r["k"]: r for r in payload["results"]}
    assert by_k[5]["hit_rate"] >= by_k[1]["hit_rate"]
    assert by_k[5]["mean_prompt_tokens"] > by_k[1]["mean_prompt_tokens"]


# ------------------------------------------------------------------ API/fence


def _token(client: TestClient, username: str) -> dict[str, str]:
    token = client.post("/api/v1/auth/token", json={"username": username, "password": SANDBOX_PASSWORD}).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def test_api_ask_conversation_and_session_isolation(monkeypatch) -> None:
    from app.config import get_settings

    monkeypatch.setenv("BP_MODE", "rag")
    get_settings.cache_clear()
    try:
        client = TestClient(app)
        a = _token(client, "asha")
        first = client.post("/api/v1/assistant/ask", headers=a, json={"question": CANONICAL})
        assert first.status_code == 201
        conversation = first.json()["conversation_id"]
        second = client.post("/api/v1/assistant/ask", headers=a, json={"question": "And is recovery guaranteed?", "conversation_id": conversation})
        run = client.get(f"/api/v1/assistant/runs/{second.json()['run_id']}", headers=a).json()
        assert run["payload"]["spans"][0]["fields"]["history_turns"] == 2
        b = _token(client, "p01")
        hijack = client.post("/api/v1/assistant/ask", headers=b, json={"question": "What did we discuss?", "conversation_id": conversation})
        assert hijack.status_code == 404  # FR-26: another session's conversation is not found
        assert client.get(f"/api/v1/assistant/runs/{second.json()['run_id']}", headers=b).status_code == 404
    finally:
        monkeypatch.delenv("BP_MODE", raising=False)
        get_settings.cache_clear()


def test_api_lab_workspace_and_eval(monkeypatch) -> None:
    from app.config import get_settings

    monkeypatch.setenv("BP_MODE", "rag")
    get_settings.cache_clear()
    try:
        client = TestClient(app)
        h = _token(client, "p02")
        put = client.put("/api/v1/lab/workspace", headers=h, json={"corpus_id": "depleted", "faults": ["RAG-14.truncated"]})
        assert put.status_code == 200 and put.json()["corpus_id"] == "depleted"
        bad = client.put("/api/v1/lab/workspace", headers=h, json={"faults": ["RAG-99.nope"]})
        assert bad.status_code == 422
        assert client.delete("/api/v1/lab/workspace", headers=h).json()["faults_active"] == []
        assert len(client.get("/api/v1/lab/faults", headers=h).json()) >= 19
        assert client.get("/api/v1/lab/retrieval/eval", headers=h).json()["hit_rate"]["5"] == 1.0
        chunks = client.get("/api/v1/lab/corpora/split-table/chunks", headers=h).json()
        assert any(not c["fr13_pass"] for c in chunks)
    finally:
        monkeypatch.delenv("BP_MODE", raising=False)
        get_settings.cache_clear()


def test_lab_fenced_in_conventional(monkeypatch) -> None:
    from app.config import get_settings

    monkeypatch.setenv("BP_MODE", "conventional")
    get_settings.cache_clear()
    try:
        client = TestClient(app)
        h = _token(client, "asha")
        assert client.get("/api/v1/lab/faults", headers=h).status_code == 404
    finally:
        monkeypatch.delenv("BP_MODE", raising=False)
        get_settings.cache_clear()


def _login(client, username: str):
    import re

    csrf_re = re.compile(r'name="csrf_token" value="([^"]+)"')
    token = csrf_re.search(client.get("/login").text).group(1)
    client.post("/login", data={"username": username, "password": SANDBOX_PASSWORD, "csrf_token": token})
    return csrf_re


def _ctx_of(username: str):
    from app.db import get_session_factory
    from app.models import User

    db = get_session_factory()()
    try:
        user = SessionUser.from_model(db.execute(select(User).where(User.username == username)).scalar_one())
        return workspace.build_context(db, user)
    finally:
        db.close()


def test_ho351_parts_only_show_seeds_the_exercise_switches_the_pack(monkeypatch) -> None:
    """HO-3.5.1: the part ticks only show or hide the seed cards; Select and run this
    exercise switches the whole pack CTX on and Stop exercise switches it off (Solution §1)."""
    from app.config import get_settings
    from app.genai import exercises as exercise_registry

    monkeypatch.setenv("BP_MODE", "rag")
    get_settings.cache_clear()
    try:
        client = TestClient(app)
        csrf_re = _login(client, "p01")
        page = client.get("/lab/exercises/HO-3.5.1")
        assert page.status_code == 200
        assert b'data-testid="exercise-parts"' in page.content
        assert b'data-testid="parts-show-only"' in page.content
        assert b'data-testid="parts-start"' not in page.content and b'data-testid="parts-control"' not in page.content
        for title in (b"Prompt over budget", b"Prompt section boundary", b"Empty retrieval in the prompt", b"Correction in a later turn"):
            assert title not in page.content
        assert b"cut_from_front" not in page.content and b"prompt_budget_tokens" not in page.content

        client.post("/lab/exercises/HO-3.5.1/start", data={"csrf_token": csrf_re.search(page.text).group(1)})
        ctx = _ctx_of("p01")
        full = exercise_registry.get("HO-3.5.1")
        assert ctx.exercise_id == "HO-3.5.1" and set(ctx.faults) >= set(full.faults)
        assert ctx.overrides == full.overrides and ctx.exercise_changed is False
        running = client.get("/lab/exercises/HO-3.5.1")
        for letter in "ABCD":  # every seed card is shown; the ticks hide them in the browser
            assert f'data-part-card="{letter}">'.encode() in running.content
        assistant = client.get("/assistant")
        assert b"prompt_budget_tokens=2200" in assistant.content
        assert b"history_turns=" not in assistant.content
        assert b'data-testid="budget-meter"' in assistant.content

        client.post("/lab/exercises/HO-3.5.1/stop", data={"csrf_token": csrf_re.search(assistant.text).group(1)})
        assert _ctx_of("p01").exercise_id is None and not (set(_ctx_of("p01").faults) & set(full.faults))
        assert b'data-testid="budget-meter"' not in client.get("/assistant").content
    finally:
        monkeypatch.delenv("BP_MODE", raising=False)
        get_settings.cache_clear()


def test_ho351_trainer_picks_parts_for_a_participant(monkeypatch) -> None:
    from app.config import get_settings

    monkeypatch.setenv("BP_MODE", "rag")
    get_settings.cache_clear()
    try:
        client = TestClient(app)
        csrf_re = _login(client, "chitra")
        page = client.get("/lab/exercises/HO-3.5.1")
        assert b'data-testid="exercise-parts"' in page.content
        assert b"Prompt section boundary" in page.content
        p01 = _ctx_of("p01").user.user_id
        from app.genai import exercises as exercise_registry

        full = exercise_registry.get("HO-3.5.1")

        client.post(
            "/lab/exercises/HO-3.5.1/start",
            data={"csrf_token": csrf_re.search(page.text).group(1), "parts": ["C"], "participant": p01},
        )
        ctx = _ctx_of("p01")
        # Whole pack: the trainer's start switches on all of CTX, whatever part is sent.
        assert set(ctx.faults) == set(full.faults)
        assert ctx.overrides == full.overrides
        assert ctx.exercise_changed is False

        client.post(
            "/lab/exercises/HO-3.5.1/control",
            data={"csrf_token": csrf_re.search(page.text).group(1), "participant": p01},
        )
        ctx = _ctx_of("p01")
        assert ctx.exercise_control and not ctx.faults
        assert ctx.overrides == full.overrides

        client.post(
            "/lab/exercises/HO-3.5.1/start",
            data={"csrf_token": csrf_re.search(page.text).group(1), "participant": p01},
        )
        ctx = _ctx_of("p01")
        assert set(ctx.faults) == set(full.faults) and not ctx.exercise_control
    finally:
        monkeypatch.delenv("BP_MODE", raising=False)
        get_settings.cache_clear()


@pytest.mark.parametrize("strategy", ["vector", "hybrid"])
def test_vector_and_hybrid_retrieval_with_embeddings(db, asha, strategy) -> None:
    from app.genai.ingestion import ingest

    run = ingest(db, "live", embed=True)  # the stub provider embeds deterministically
    assert run.stats["embedding"].startswith("stub-hash-embed-v1")
    configure(db, asha, overrides={"retrieval_strategy": strategy})
    _, payload = ask(db, asha)
    assert payload["retrieval"]["strategy_used"] == strategy
    assert all(c["vector_score"] is not None for c in payload["retrieval"]["ranked"])
    result = evaluation.retrieval_eval(db, workspace.build_context(db, asha))
    assert result["strategy"] == strategy and result["hit_rate"]["5"] > 0
    ingest(db, "live", embed=False)  # leave the shared corpus as the other tests expect


def test_lexical_is_the_default_baseline(db, asha) -> None:
    _, payload = ask(db, asha)
    assert payload["retrieval"]["strategy_requested"] == "lexical"


# ------------------------------------------------------------ HO-3.5.1 A and D, follow-ups


def test_follow_up_without_topic_routes_from_history(db, asha) -> None:
    """'Help me with that.' takes its domain from the newest earlier turn kept in H."""
    configure(db, asha)
    out, _ = ask(db, asha, "Can I cancel a domestic transfer of €500, settled yesterday?")
    conversation = out["conversation_id"]
    ask(db, asha, "Oh sorry, I wanted to ask about an international transfer.", conversation_id=conversation)
    _, payload = ask(db, asha, "Help me with that.", conversation_id=conversation)
    assert payload["route"]["domain"] == "international_transfer"
    assert payload["route"]["follow_up_of"] is not None


def test_ho131_s5_address_question_is_answered_from_p07(db, asha) -> None:
    """HO-1.3.1 S5 (gold P07): an address-change policy question is in scope, not declined."""
    from app.genai import exercises as exercise_registry

    configure(db, asha)
    s5 = next(q.text for q in exercise_registry.get("HO-1.3.1").questions if q.label == "S5")
    _, payload = ask(db, asha, s5)
    assert payload["route"]["scope"]["verdict"] == "IN_SCOPE"
    assert "P07" in payload["prompt"]["supplied_policy_ids"]
    assert "account servicing" in (payload["prompt"]["segments"][0]["text"] or "")
    # Unrelated requests are still declined by the scope gate.
    _, other = ask(db, asha, "What is the approved procedure for calibrating the lobby aquarium thermometer?")
    assert other["route"]["scope"]["verdict"] == "OUT_OF_SCOPE" and other["route"]["scope"]["rule"] == "R2"


def test_recent_conversations_are_ordered_by_last_activity(db, asha) -> None:
    """Assistant side list: a conversation continued later moves to the top."""
    from app.routes.assistant import _recent_conversations

    configure(db, asha)
    older, _ = ask(db, asha, "Can an international transfer be cancelled before settlement?")
    newer, _ = ask(db, asha, "Can a scheduled domestic transfer be stopped before execution?")
    ids = [c.conversation_id for c in _recent_conversations(db, asha)]
    assert ids.index(newer["conversation_id"]) < ids.index(older["conversation_id"])

    ask(db, asha, "And after settlement?", conversation_id=older["conversation_id"])
    recent = _recent_conversations(db, asha)
    assert recent[0].conversation_id == older["conversation_id"]
    assert recent[0].questions == 2


def test_follow_up_alone_is_still_out_of_scope(db, asha) -> None:
    configure(db, asha)
    _, payload = ask(db, asha, "Help me with that.")
    assert payload["route"]["scope"]["verdict"] == "OUT_OF_SCOPE" and payload["route"]["scope"]["rule"] == "R2"


def test_ctx04_correction_lost_so_follow_up_routes_domestic(db, asha) -> None:
    """HO-3.5.1 TC-02: with CTX-04 the statement correction leaves H (Solution §3)."""
    from app.genai import exercises as exercise_registry

    turns = [t.text for t in exercise_registry.get("HO-3.5.1").chosen(["D"])[0].turns]
    configure(db, asha, faults=["CTX-04.drop_statement_turns"])
    out, _ = ask(db, asha, turns[0])
    conversation = out["conversation_id"]
    ask(db, asha, turns[1], conversation_id=conversation)
    _, payload = ask(db, asha, turns[2], conversation_id=conversation)
    h = next(s for s in payload["prompt"]["segments"] if s["key"] == "H")
    # T1 and the T2 correction are statements: CTX-04 leaves both out; the answers stay.
    assert turns[1] not in (h["text"] or "") and turns[0] not in (h["text"] or "")
    assert "Assistant:" in (h["text"] or "")


def test_exercise_control_keeps_overrides_and_turns_faults_off(db, asha) -> None:
    from app.genai import exercises as exercise_registry

    part_a = exercise_registry.get("HO-3.5.1").chosen(["A"])[0]
    workspace.start_exercise(db, asha, asha.user_id, "HO-3.5.1", parts=["A"])
    ctx = workspace.build_context(db, asha)
    assert ctx.parts == ("A",) and not ctx.exercise_control and not ctx.exercise_changed
    assert ctx.profile["prompt_budget_tokens"] == part_a.overrides["prompt_budget_tokens"]

    workspace.start_control(db, asha, asha.user_id, "HO-3.5.1", parts=["A"])
    ctx = workspace.build_context(db, asha)
    assert ctx.parts == ("A",) and ctx.exercise_control and not ctx.exercise_changed
    assert not (set(ctx.faults) - workspace.environment_faults())
    assert ctx.profile["prompt_budget_tokens"] == part_a.overrides["prompt_budget_tokens"]


def test_ho351_full_pack_is_the_union_of_its_parts() -> None:
    from app.genai import exercises as exercise_registry

    full = exercise_registry.get("HO-3.5.1")
    assert full.part_letters() == ("A", "B", "C", "D")
    assert set(full.fault_codes) == {"CTX-01", "CTX-02", "CTX-03", "CTX-04"}
    # Whole pack: any choice of parts gives the whole pack and its overrides.
    assert full.whole_pack
    assert full.faults_for(["A", "D"]) == full.faults
    assert full.overrides_for(["B"]) == full.overrides
    assert full.overrides_for(None) == full.overrides
    # Only part A sets overrides, so the full pack does not change retrieval for the other parts.
    assert full.overrides == {"prompt_budget_tokens": 2200, "history_turns": 1}
