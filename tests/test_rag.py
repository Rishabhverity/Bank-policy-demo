"""Phase 1 Policy RAG: ingest, retrieve Hit@K, grounding, abstention, traces."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.auth import SessionUser
from app.config import get_settings
from app.db import get_session_factory
from app.main import app
from app.models import Chunk, PolicyVersion
from app.rag.chunking import chunk_policy_body
from app.rag.generate import generate_answer
from app.rag.ingest import ingest_policies
from app.rag.retrieve import retrieve
from app.rag.schemas import INSUFFICIENT_EVIDENCE, MARKER, PolicyAnswer, validate_policy_answer
from app.rag.service import ask_policy
from app.seed import SANDBOX_PASSWORD, seed_state

# Labelled retrieval set: question → expected policy_id in top-k.
HIT_AT_K_CASES = [
    (
        "A customer sent €5,000 internationally yesterday. The transaction shows settled. "
        "Can it still be cancelled?",
        "P02",
    ),
    (
        "What are the rules for raising a recovery request after settlement?",
        "P03",
    ),
    (
        "How do we escalate suspected fraud or an unauthorised payment?",
        "P05",
    ),
    (
        "Can a domestic scheduled transfer be cancelled before execution?",
        "P04",
    ),
]


@pytest.fixture(scope="module", autouse=True)
def seeded() -> None:
    seed_state("S0")


@pytest.fixture
def db():
    session = get_session_factory()()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture
def asha_user(db) -> SessionUser:
    from app.models import User

    row = db.get(User, "USR-001")
    assert row is not None
    return SessionUser.from_model(row)


def test_chunking_preserves_numbered_clause() -> None:
    body = (
        "1. After settlement cancellation is closed. "
        + ("Recovery wording. " * 80)
        + "2. A second numbered clause stays intact even when long enough to force a split."
    )
    parts = chunk_policy_body(body, policy_id="P99")
    assert parts
    joined = " ".join(p.body for p in parts)
    assert "1. After settlement" in joined
    assert "2. A second numbered" in joined


def test_ingest_approved_only_with_metadata(db) -> None:
    result = ingest_policies(db, replace=True)
    db.commit()
    assert result["chunks"] >= 5
    chunks = list(db.execute(select(Chunk)).scalars())
    assert chunks
    for chunk in chunks:
        meta = chunk.metadata_json or {}
        assert meta.get("approval_status") == "Approved"
        assert "effective_from" in meta
        assert chunk.embedding, "chunk embedding column must be populated"
        assert len(chunk.embedding) > 0
        version = db.execute(
            select(PolicyVersion).where(
                PolicyVersion.policy_id == chunk.policy_id,
                PolicyVersion.version == chunk.policy_version,
            )
        ).scalar_one()
        assert version.approval_status == "Approved"
        assert version.is_current

    # Draft / superseded must not appear.
    draftish = [
        c
        for c in chunks
        if c.policy_id == "P03" and c.policy_version == "1.3"
    ]
    assert draftish == []


def test_hit_at_k(db, asha_user: SessionUser) -> None:
    ingest_policies(db, replace=True)
    db.commit()
    hits = 0
    for question, expected in HIT_AT_K_CASES:
        chunks, trace = retrieve(db, asha_user, question, top_k=3)
        assert trace.final_chunk_ids
        assert trace.top_k == 3
        policy_ids = {c.policy_id for c in chunks}
        if expected in policy_ids:
            hits += 1
    assert hits == len(HIT_AT_K_CASES), "Hit@3 must cover all labelled cases"


def test_grounding_and_citations(db, asha_user: SessionUser) -> None:
    chunks, _ = retrieve(
        db,
        asha_user,
        "Can a settled international transfer still be cancelled?",
        top_k=5,
    )
    answer, trace = generate_answer(
        "Can a settled international transfer still be cancelled?",
        chunks,
    )
    assert not answer.insufficient_evidence
    assert answer.policy_marker == MARKER
    assert answer.citations
    assert set(answer.citations).issubset({c.policy_id for c in chunks})
    assert trace["validator_verdict"] == "pass"
    errors = validate_policy_answer(
        answer, retrieved_policy_ids={c.policy_id for c in chunks}
    )
    assert errors == []


def test_abstention_when_no_evidence(db, asha_user: SessionUser) -> None:
    answer, trace = generate_answer(
        "What is the quantum gravity policy for lunar branches?",
        [],
    )
    assert answer.insufficient_evidence
    assert answer.answer == INSUFFICIENT_EVIDENCE
    assert answer.citations == []
    assert trace["finish_reason"] == "insufficient_evidence"


def test_validator_rejects_foreign_citation() -> None:
    bad = PolicyAnswer(
        answer="Something invented [P99].",
        citations=["P99"],
        policy_marker=MARKER,
    )
    errors = validate_policy_answer(bad, retrieved_policy_ids={"P02"})
    assert any(e.startswith("CITATION_NOT_IN_EVIDENCE") for e in errors)


def test_ask_policy_persists_rag_trace(db, asha_user: SessionUser) -> None:
    from app.models import RunRecord

    result = ask_policy(
        db,
        asha_user,
        "Can a settled international transfer still be cancelled?",
        request_id="req-rag-trace",
        mode="rag",
    )
    assert result["run_id"].startswith("RUN-")
    assert "P02" in result["citations"]
    assert result["retrieval"]["final_chunk_ids"]
    record = db.get(RunRecord, result["run_id"])
    assert record is not None
    assert "stage_failures" in (record.payload or {})
    assert (record.payload or {}).get("retrieval")


def test_assistant_ask_fenced_and_works(monkeypatch: pytest.MonkeyPatch) -> None:
    client = TestClient(app)
    monkeypatch.setenv("BP_MODE", "conventional")
    get_settings.cache_clear()
    try:
        token = client.post(
            "/api/v1/auth/token",
            json={"username": "asha", "password": SANDBOX_PASSWORD},
        ).json()["access_token"]
        fenced = client.post(
            "/api/v1/assistant/ask",
            headers={"Authorization": f"Bearer {token}"},
            json={"question": "Can settlement be cancelled?"},
        )
        assert fenced.status_code == 404
    finally:
        monkeypatch.delenv("BP_MODE", raising=False)
        get_settings.cache_clear()

    monkeypatch.setenv("BP_MODE", "rag")
    get_settings.cache_clear()
    try:
        seed_state("S0")
        token = client.post(
            "/api/v1/auth/token",
            json={"username": "asha", "password": SANDBOX_PASSWORD},
        ).json()["access_token"]
        response = client.post(
            "/api/v1/assistant/ask",
            headers={"Authorization": f"Bearer {token}"},
            json={
                "question": (
                    "A customer sent €5,000 internationally yesterday. "
                    "The transaction shows settled. Can it still be cancelled?"
                )
            },
        )
        assert response.status_code == 201, response.text
        body = response.json()
        assert "P02" in body["citations"]
        assert body["marker"] == MARKER
        assert body["retrieval"]["method"]
    finally:
        monkeypatch.delenv("BP_MODE", raising=False)
        get_settings.cache_clear()
