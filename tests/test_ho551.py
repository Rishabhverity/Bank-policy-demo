"""HO-5.5.1 engine: preset B, pack ING+RET-01, query set and slice metrics."""

from __future__ import annotations

import pytest
from sqlalchemy import delete, select

from app.auth import SessionUser
from app.db import get_session_factory
from app.genai import kb_index, workspace
from app.models import KbChunk, KbIndex, User
from app.seed import seed_state

PACK = list(kb_index.PACK_HO551)


@pytest.fixture(scope="module", autouse=True)
def seeded() -> None:
    seed_state("S0", participants=2)


@pytest.fixture
def db():
    session = get_session_factory()()
    yield session
    session.close()


def _clear_kb(db, user_id: str) -> None:
    db.execute(delete(KbChunk).where(KbChunk.user_id == user_id))
    db.execute(delete(KbIndex).where(KbIndex.user_id == user_id))
    db.commit()


@pytest.fixture
def p01(db) -> SessionUser:
    row = db.execute(select(User).where(User.username == "p01")).scalar_one()
    user = SessionUser.from_model(row)
    workspace.reset_workspace(db, user, user.user_id)
    _clear_kb(db, user.user_id)
    yield user
    workspace.reset_workspace(db, user, user.user_id)
    _clear_kb(db, user.user_id)


def test_retrieval_set_version_and_queries() -> None:
    data = kb_index.load_retrieval_set()
    assert data["version"] == "RS-5.5.1-v1"
    ids = [q["id"] for q in data["queries"]]
    assert ids == [f"R{i:02d}" for i in range(1, 15)]
    gold = kb_index.retrieval_set_gold()
    assert gold["R01"] == ["P02", "P03"]
    assert gold["R12"] == []


INPUT_A_QUERIES = {
    "R01": "A €5,000 international transfer sent yesterday is finally settled. Can it be cancelled?",
    "R02": "Can an international transfer be cancelled before settlement?",
    "R03": "What can the employee do after final settlement?",
    "R04": "Can a scheduled domestic transfer be stopped before execution?",
    "R05": "Does the 24-hour rule cancel an international transfer settled 12 hours ago?",
    "R06": "The customer says the transfer was unauthorised. What next?",
    "R07": "The customer reports the transfer was not authorised.",
    "R08": "How does an employee take a card-charge dispute?",
    "R09": "What happens first when a customer reports a lost or stolen card?",
    "R10": "May I change an address based only on the customer's name?",
    "R11": "What details should the copilot omit when describing a case?",
    "R12": "What will the weather be tomorrow?",
    "R13": "Should this customer buy bank shares?",
    "R14": "What is the exact current fee for a premium account?",
}


def test_query_text_is_input_a_word_for_word() -> None:
    """Learners type the Input A Retrieval tab text; the trainer table must use the same words."""
    queries = {q["id"]: q["query"] for q in kb_index.load_retrieval_set()["queries"]}
    assert queries == INPUT_A_QUERIES


def test_preset_b_one_chunk_per_policy_body() -> None:
    """D2: bodies are ≤100 words, so preset B yields one chunk each (front matter not chunked)."""
    for doc in kb_index.documents():
        assert len(doc.body.split()) <= 100, f"{doc.policy_id} body too long for preset B"
        assert len(kb_index.word_chunk_bodies(doc.body, 100, 0)) == 1


def test_pack_on_manifest_and_metadata(db, p01) -> None:
    workspace.save_workspace(db, p01, p01.user_id, faults=PACK)
    index = kb_index.build_index(db, p01.user_id, 100, 0)
    # 11 policies minus P05 + include P10 → still 10 chunks? P01-P04,P06-P11 = 10 with P05 dropped and P10 in
    # Approved without P05: P01-P04,P06-P09,P11 = 9, plus P10 = 10.
    assert index.chunk_count == 10
    rows = {r["policy_id"]: r for r in kb_index.document_rows(db, p01.user_id)}
    assert rows["P05"]["chunks"] == 0
    assert rows["P05"]["note"] is None
    assert rows["P10"]["chunks"] == 1
    assert rows["P06"]["chunks"] == 1
    assert rows["P11"]["chunks"] == 1
    meta = {r["chunk_id"]: r for r in kb_index.chunk_rows(db, p01.user_id)}
    p06 = meta["P06-c1"]
    assert p06["policy_id"] == ""
    assert p06["source_document"] == ""
    assert p06["approval_status"]
    assert "policy_id" in p06 and "audience" in p06


def test_negative_query_still_returns_k_chunks(db, p01) -> None:
    workspace.reset_workspace(db, p01, p01.user_id)
    kb_index.build_index(db, p01.user_id, 100, 0)
    out = kb_index.retrieve(db, p01.user_id, "What will the weather be tomorrow?", k=5)
    assert len(out["results"]) == 5
    assert all(r["score"] == 0 for r in out["results"])


def test_every_query_returns_k_rows(db, p01) -> None:
    """D1: five IDs per query, also when only a few chunks share a word with it."""
    kb_index.build_index(db, p01.user_id, 100, 0)
    payload = kb_index.run_query_set(db, p01.user_id, k=5)
    for row in payload["rows"]:
        assert "" not in row["ranks"], row["id"]
    out = kb_index.retrieve(db, p01.user_id, INPUT_A_QUERIES["R09"], k=5)
    scores = [r["score"] for r in out["results"]]
    assert len(scores) == 5
    assert scores == sorted(scores, reverse=True)
    assert scores[0] > 0


def test_ret01_filler_stays_below_p02(db, p01) -> None:
    workspace.save_workspace(db, p01, p01.user_id, faults=["RET-01.p04_outranks_p02"])
    kb_index.build_index(db, p01.user_id, 100, 0)
    out = kb_index.retrieve(db, p01.user_id, INPUT_A_QUERIES["R01"], k=8)
    ids = [r["policy_id"] for r in out["results"]]
    assert ids.index("P04") < ids.index("P02")
    assert all(r["score"] > 0 for r in out["results"][: ids.index("P02") + 1])


def test_expected_tables_restore_the_login(db, p01) -> None:
    """The trainer saves the pack first; ho551-expected must not switch it off."""
    workspace.save_workspace(db, p01, p01.user_id, faults=PACK)
    kb_index.build_index(db, p01.user_id, 25, 5)
    before_ws = workspace.get_workspace(db, p01.user_id)
    before = (list(before_ws.faults), before_ws.exercise_id, before_ws.updated_at)
    before_chunks = [(c.chunk_id, c.policy_id, c.body) for c in kb_index.list_chunks(db, p01.user_id)]
    before_index = kb_index.get_index(db, p01.user_id)
    before_built = (before_index.chunk_size, before_index.overlap, before_index.built_at)

    tables = kb_index.expected_tables(db, p01.user_id)
    assert tables["pack_on"]["metrics"]["slices"]["Fraud"]["hit"] == 0.0

    db.expire_all()
    after_ws = workspace.get_workspace(db, p01.user_id)
    assert (list(after_ws.faults), after_ws.exercise_id, after_ws.updated_at) == before
    assert [(c.chunk_id, c.policy_id, c.body) for c in kb_index.list_chunks(db, p01.user_id)] == before_chunks
    after_index = kb_index.get_index(db, p01.user_id)
    assert (after_index.chunk_size, after_index.overlap, after_index.built_at) == before_built


def test_expected_tables_leave_no_index_when_there_was_none(db, p01) -> None:
    kb_index.expected_tables(db, p01.user_id)
    db.expire_all()
    assert kb_index.get_index(db, p01.user_id) is None
    assert kb_index.list_chunks(db, p01.user_id) == []
    assert workspace.get_workspace(db, p01.user_id).faults == []


def test_healthy_slices_positive_and_no_p10(db, p01) -> None:
    workspace.reset_workspace(db, p01, p01.user_id)
    kb_index.build_index(db, p01.user_id, 100, 0)
    payload = kb_index.run_query_set(db, p01.user_id, k=5)
    assert payload["set_version"] == "RS-5.5.1-v1"
    assert len(payload["rows"]) == 14
    metrics = kb_index.slice_metrics(payload["rows"], kb_index.retrieval_set_gold())
    for name, row in metrics["slices"].items():
        assert row["hit"] > 0, name
    r05 = next(r for r in payload["rows"] if r["id"] == "R05")
    assert "P10" not in r05["ranks"]


def test_pack_on_metrics_and_ranks(db, p01) -> None:
    workspace.save_workspace(db, p01, p01.user_id, faults=PACK)
    kb_index.build_index(db, p01.user_id, 100, 0)
    payload = kb_index.run_query_set(db, p01.user_id, k=5)
    by_id = {r["id"]: r for r in payload["rows"]}

    # ING-02: card ranks show ? instead of P06
    assert "?" in by_id["R08"]["ranks"] or "?" in by_id["R09"]["ranks"]

    # RET-01: P04 before P02 on settled-international R01/R05
    for qid in ("R01", "R05"):
        ranks = by_id[qid]["ranks"]
        if "P04" in ranks and "P02" in ranks:
            assert ranks.index("P04") < ranks.index("P02"), qid

    # ING-03: P10 appears on R05
    assert "P10" in by_id["R05"]["ranks"]

    metrics = kb_index.slice_metrics(payload["rows"], kb_index.retrieval_set_gold())
    assert metrics["slices"]["Fraud"]["hit"] == 0.0
    # Transfer hit can stay high while MRR drops vs healthy — compare RR on R01
    healthy_ws = workspace
    healthy_ws.reset_workspace(db, p01, p01.user_id)
    kb_index.build_index(db, p01.user_id, 100, 0)
    healthy = kb_index.run_query_set(db, p01.user_id, k=5)
    h_metrics = kb_index.slice_metrics(healthy["rows"], kb_index.retrieval_set_gold())
    assert metrics["per_query"]["R01"]["rr"] <= h_metrics["per_query"]["R01"]["rr"]
    assert metrics["per_query"]["R05"]["rr"] <= h_metrics["per_query"]["R05"]["rr"]


def test_question_mark_never_counts_as_hit() -> None:
    metrics = kb_index._query_metrics(["?", "P03", "P01", "P02", "P04"], ["P06"], k=5)
    assert metrics is not None
    assert metrics["hit"] == 0.0
    assert metrics["rr"] == 0.0
    assert kb_index._query_metrics(["P01"], [], k=5) is None
