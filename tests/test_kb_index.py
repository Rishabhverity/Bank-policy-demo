"""Knowledge Base screen (HO-1.2.1): word chunking, private indexes, ING-03 on P10."""

from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, func, select

from app.auth import SessionUser
from app.db import get_session_factory
from app.genai import kb_index, workspace
from app.main import app
from app.models import Chunk, KbChunk, KbIndex, User
from app.seed import SANDBOX_PASSWORD, seed_state

CSRF_PATTERN = re.compile(r'name="csrf_token" value="([^"]+)"')

P10_QUESTION = "Does the 24-hour rule cancel an international transfer settled 12 hours ago?"
SETTLED_INTL_QUESTION = "A settled international transfer — can the customer cancel it?"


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


@pytest.fixture
def p02(db) -> SessionUser:
    row = db.execute(select(User).where(User.username == "p02")).scalar_one()
    user = SessionUser.from_model(row)
    workspace.reset_workspace(db, user, user.user_id)
    _clear_kb(db, user.user_id)
    yield user
    workspace.reset_workspace(db, user, user.user_id)
    _clear_kb(db, user.user_id)


def test_preset_counts_with_ing03_include_p10(db, p01) -> None:
    workspace.save_workspace(db, p01, p01.user_id, faults=["ING-03.withdrawn_indexed"])
    a = kb_index.build_index(db, p01.user_id, 25, 5)
    assert a.chunk_count == 44
    b = kb_index.build_index(db, p01.user_id, 100, 0)
    assert b.chunk_count == 11
    assert any(c.policy_id == "P10" for c in kb_index.list_chunks(db, p01.user_id))


def test_healthy_build_excludes_withdrawn_p10(db, p01) -> None:
    workspace.reset_workspace(db, p01, p01.user_id)
    index = kb_index.build_index(db, p01.user_id, 100, 0)
    assert index.chunk_count == 10
    rows = {r["policy_id"]: r for r in kb_index.document_rows(db, p01.user_id)}
    assert rows["P10"]["chunks"] == 0
    assert rows["P10"]["note"] == "excluded: withdrawn"
    hits = kb_index.retrieve(db, p01.user_id, P10_QUESTION, k=5)
    assert all(r["policy_id"] != "P10" for r in hits["results"])


def test_ing03_makes_p10_retrievable_on_kb_screen(db, p01) -> None:
    workspace.save_workspace(db, p01, p01.user_id, faults=["ING-03.withdrawn_indexed"])
    kb_index.build_index(db, p01.user_id, 100, 0)
    rows = {r["policy_id"]: r for r in kb_index.document_rows(db, p01.user_id)}
    assert rows["P10"]["chunks"] > 0
    assert rows["P10"]["note"] is None
    hits = kb_index.retrieve(db, p01.user_id, P10_QUESTION, k=5)
    assert any(r["policy_id"] == "P10" for r in hits["results"])


def test_indexes_are_private_per_login(db, p01, p02) -> None:
    workspace.reset_workspace(db, p01, p01.user_id)
    workspace.reset_workspace(db, p02, p02.user_id)
    kb_index.build_index(db, p01.user_id, 25, 5)
    assert kb_index.get_index(db, p02.user_id) is None
    assert kb_index.list_chunks(db, p02.user_id) == []
    live_before = db.execute(select(func.count()).select_from(Chunk).where(Chunk.corpus_id == "live")).scalar_one()
    kb_index.build_index(db, p02.user_id, 100, 0)
    assert kb_index.get_index(db, p01.user_id).chunk_count == 41  # A without P10
    assert kb_index.get_index(db, p02.user_id).chunk_count == 10
    live_after = db.execute(select(func.count()).select_from(Chunk).where(Chunk.corpus_id == "live")).scalar_one()
    assert live_after == live_before


def test_ing01_silently_drops_p05_on_kb_build(db, p01) -> None:
    workspace.reset_workspace(db, p01, p01.user_id)
    healthy = kb_index.build_index(db, p01.user_id, 100, 0)
    assert healthy.chunk_count == 10
    rows = {r["policy_id"]: r for r in kb_index.document_rows(db, p01.user_id)}
    assert rows["P05"]["chunks"] == 1
    assert rows["P05"]["note"] is None

    workspace.save_workspace(db, p01, p01.user_id, faults=["ING-01.p05_silent_parse"])
    faulted = kb_index.build_index(db, p01.user_id, 100, 0)
    assert faulted.chunk_count == 9
    assert faulted.settings.get("p05_silent_parse") is True
    rows = {r["policy_id"]: r for r in kb_index.document_rows(db, p01.user_id)}
    assert rows["P05"]["chunks"] == 0
    assert rows["P05"]["note"] is None  # silent: no error recorded
    assert list(kb_index.list_chunks(db, p01.user_id, policy_id="P05")) == []
    hits = kb_index.retrieve(db, p01.user_id, "The customer reports the transfer was not authorised.", k=5)
    assert all(r["policy_id"] != "P05" for r in hits["results"])


def _first_ranks(results: list[dict], policies: set[str]) -> dict[str, int]:
    first: dict[str, int] = {}
    for r in results:
        pid = r["policy_id"] or r["chunk_id"].split("-c", 1)[0]
        if pid in policies and pid not in first:
            first[pid] = r["rank"]
    return first


def test_ret01_p04_outranks_p02_on_settled_international(db, p01) -> None:
    workspace.reset_workspace(db, p01, p01.user_id)
    kb_index.build_index(db, p01.user_id, 100, 0)  # preset B
    healthy = kb_index.retrieve(db, p01.user_id, SETTLED_INTL_QUESTION, k=5)
    first = _first_ranks(healthy["results"], {"P02", "P04"})
    assert "P02" in first and "P04" in first
    assert first["P02"] < first["P04"], "healthy: P02 should outrank P04"

    workspace.save_workspace(db, p01, p01.user_id, faults=["RET-01.p04_outranks_p02"])
    faulted = kb_index.retrieve(db, p01.user_id, SETTLED_INTL_QUESTION, k=5)
    assert faulted.get("ret01_p04_outranks") is True
    faulted_first = _first_ranks(faulted["results"], {"P02", "P04"})
    assert "P02" in faulted_first and "P04" in faulted_first
    assert faulted_first["P04"] < faulted_first["P02"], "RET-01: P04 must outrank P02"


def test_ing02_blanks_p06_policy_id_and_source(db, p01) -> None:
    workspace.reset_workspace(db, p01, p01.user_id)
    healthy = kb_index.build_index(db, p01.user_id, 100, 0)
    p06 = next(c for c in kb_index.list_chunks(db, p01.user_id) if c.chunk_id.startswith("P06-"))
    assert p06.policy_id == "P06"
    assert p06.source_document.endswith("p06-card-dispute-intake.md")

    workspace.save_workspace(db, p01, p01.user_id, faults=["ING-02.p06_empty_ids"])
    faulted = kb_index.build_index(db, p01.user_id, 100, 0)
    assert faulted.settings.get("p06_empty_ids") is True
    rows = {r["policy_id"]: r for r in kb_index.document_rows(db, p01.user_id)}
    assert rows["P06"]["chunks"] == 1
    broken = next(c for c in kb_index.list_chunks(db, p01.user_id) if c.chunk_id.startswith("P06-"))
    assert broken.chunk_id == "P06-c1"
    assert broken.policy_id == ""
    assert broken.source_document == ""
    assert list(kb_index.list_chunks(db, p01.user_id, policy_id="P06")) == []
    csv_text = kb_index.chunks_csv(db, p01.user_id)
    assert "P06-c1" in csv_text
    assert ",P06," not in csv_text.split("P06-c1", 1)[1].splitlines()[0]


def test_knowledge_base_page_and_fence(db, p01, monkeypatch) -> None:
    from app.config import get_settings

    monkeypatch.setenv("BP_MODE", "rag")
    get_settings.cache_clear()
    try:
        client = TestClient(app)
        token = CSRF_PATTERN.search(client.get("/login").text).group(1)
        client.post("/login", data={"username": "p01", "password": SANDBOX_PASSWORD, "csrf_token": token})
        page = client.get("/lab/knowledge-base")
        assert page.status_code == 200
        assert b"Knowledge base" in page.content
        assert b'data-testid="kb-documents"' in page.content
        assert b'data-testid="kb-policy-detail"' in page.content
        assert b'data-testid="kb-build"' not in page.content
        assert b'data-testid="kb-chunks"' not in page.content
        assert b'data-testid="kb-retrieve"' not in page.content
        assert b'data-testid="nav-knowledge"' in page.content
        assert b'data-testid="lab-nav-knowledge"' not in page.content

        monkeypatch.setenv("BP_MODE", "conventional")
        get_settings.cache_clear()
        fenced = client.get("/lab/knowledge-base")
        assert fenced.status_code == 403
    finally:
        monkeypatch.delenv("BP_MODE", raising=False)
        get_settings.cache_clear()


def test_ho121_workbench_build_presets_and_custom(db, p01, monkeypatch) -> None:
    from app.config import get_settings

    monkeypatch.setenv("BP_MODE", "rag")
    get_settings.cache_clear()
    try:
        client = TestClient(app)
        token = CSRF_PATTERN.search(client.get("/login").text).group(1)
        client.post("/login", data={"username": "p01", "password": SANDBOX_PASSWORD, "csrf_token": token})

        page = client.get("/lab/exercises/HO-1.2.1")
        assert page.status_code == 200
        assert b'data-testid="ho121-workbench"' in page.content
        assert b'data-testid="ho121-settings"' in page.content
        assert b'data-testid="ho121-chunks"' in page.content
        assert b'data-testid="ho121-retrieve"' in page.content
        # D-01 / Exercise Step 2: presets A and B plus the learner's own size and overlap.
        assert b'name="chunk_size"' in page.content
        assert b'name="overlap"' in page.content
        assert b'<option value="CUSTOM"' in page.content
        assert b'data-size="25" data-overlap="5"' in page.content
        assert b'data-size="100" data-overlap="0"' in page.content
        assert b">Chunk size (words)<" in page.content
        assert b">Overlap (words)<" in page.content
        # The Step 2 text is in the learner's exercise doc, not repeated on the page.
        assert "64 to 89 words" not in page.text and 'settings-hint"' not in page.text
        assert "no custom size" not in page.text

        start = CSRF_PATTERN.search(page.text).group(1)
        client.post("/lab/exercises/HO-1.2.1/start", data={"csrf_token": start})

        build_page = client.get("/lab/exercises/HO-1.2.1")
        csrf = CSRF_PATTERN.search(build_page.text).group(1)
        built = client.post(
            "/lab/exercises/HO-1.2.1/build",
            data={"csrf_token": csrf, "preset": "B"},
            follow_redirects=True,
        )
        assert built.status_code == 200
        assert b'data-testid="ho121-built"' in built.content
        assert b"Index built: 11 chunks" in built.content
        assert b'data-testid="ho121-doc-chunks-P10"' in built.content

        csrf = CSRF_PATTERN.search(built.text).group(1)
        retrieved = client.post(
            "/lab/exercises/HO-1.2.1/retrieve",
            data={"csrf_token": csrf, "question": P10_QUESTION, "k": "3"},
        )
        assert retrieved.status_code == 200
        assert b'data-testid="ho121-retrieve-meta"' in retrieved.content
        assert b"P10" in retrieved.content
        # Note §7 K4: effective dates in the chunk viewer; K1: audience in the document list.
        assert re.search(r'data-testid="ho121-chunk-to-P10-c1">2024-12-31<', retrieved.text)
        assert re.search(r'data-testid="ho121-chunk-from-P02-c1">\d{4}-\d{2}-\d{2}<', retrieved.text)
        assert "<th>Audience</th>" in retrieved.text
        # K4 only: no source document or audience in the chunk viewer, no dates in results.
        assert "ho121-chunk-source-" not in retrieved.text
        assert "ho121-chunk-audience-" not in retrieved.text
        assert "ho121-hit-from-" not in retrieved.text

        # Exercise Step 3 / Note K6: both CSVs can be downloaded from the workbench.
        assert b'data-testid="ho121-chunks-csv"' in retrieved.content
        assert b'data-testid="ho121-retrieval-csv"' in retrieved.content
        chunks_csv = client.get("/lab/knowledge-base/chunks.csv")
        assert chunks_csv.status_code == 200 and chunks_csv.text.startswith("chunk_id,")
        assert chunks_csv.text.count("\n") == 12  # header + 11 chunks (preset B, ING-03 on)
        results_csv = client.get("/lab/knowledge-base/retrieval.csv", params={"question": P10_QUESTION, "k": 3})
        assert results_csv.status_code == 200 and results_csv.text.startswith("measured_at,")
        assert "P10-c1" in results_csv.text
        assert results_csv.text.splitlines()[0].endswith("approval_status,text")

        # N-01: with preset B built, the fields show B's values and are locked.
        assert '<option value="B" data-size="100" data-overlap="0" selected>' in retrieved.text
        assert re.search(r'name="chunk_size"[^>]* value="100" readonly', retrieved.text)
        assert re.search(r'name="overlap"[^>]* value="0" readonly', retrieved.text)

        # D-01: Custom builds with the typed values, shown like a preset build.
        csrf = CSRF_PATTERN.search(retrieved.text).group(1)
        custom = client.post(
            "/lab/exercises/HO-1.2.1/build",
            data={"csrf_token": csrf, "preset": "CUSTOM", "chunk_size": "40", "overlap": "5"},
            follow_redirects=True,
        )
        assert custom.status_code == 200
        assert b'data-testid="ho121-built"' in custom.content
        meta = re.search(r'data-testid="ho121-index-meta">([^<]*)<', custom.text).group(1)
        assert "size 40 · overlap 5 · " in meta
        built_n = int(re.search(r"Index built: (\d+) chunks", custom.text).group(1))
        assert f"· {built_n} chunks ·" in meta
        assert built_n > 11
        # Own values: Custom stays selected and the fields stay editable.
        assert '<option value="CUSTOM" selected>' in custom.text
        assert re.search(r'name="chunk_size"[^>]* value="40" data-testid', custom.text)
        assert re.search(r'name="overlap"[^>]* value="5" data-testid', custom.text)

        # Overlap must be smaller than chunk size; whole numbers only.
        for size, overlap, message in [
            ("40", "40", "The overlap must be smaller than the chunk size."),
            ("40", "45", "The overlap must be smaller than the chunk size."),
            ("40.5", "5", "whole numbers"),
            ("40", "-1", "whole numbers"),
            ("", "5", "whole numbers"),
            ("40", "", "whole numbers"),
            ("0", "0", "at least 1 word"),
        ]:
            csrf = CSRF_PATTERN.search(custom.text).group(1)
            rejected = client.post(
                "/lab/exercises/HO-1.2.1/build",
                data={"csrf_token": csrf, "preset": "CUSTOM", "chunk_size": size, "overlap": overlap},
                follow_redirects=True,
            )
            assert rejected.status_code == 200
            assert b'data-testid="ho121-error"' in rejected.content
            assert message in rejected.text, (size, overlap)
            # The last good build is kept.
            assert "size 40 · overlap 5 · " in rejected.text

        # D-12: no limits beyond the doc's (old 10–120 in steps of 5, overlap 0–40 are gone).
        for size, overlap in [("42", "2"), ("7", "3"), ("7", "0"), ("130", "50"), ("1", "0")]:
            csrf = CSRF_PATTERN.search(custom.text).group(1)
            built = client.post(
                "/lab/exercises/HO-1.2.1/build",
                data={"csrf_token": csrf, "preset": "CUSTOM", "chunk_size": size, "overlap": overlap},
                follow_redirects=True,
            )
            assert b'data-testid="ho121-built"' in built.content, (size, overlap)
            assert b'data-testid="ho121-error"' not in built.content, (size, overlap)
            assert f"size {size} · overlap {overlap} · " in built.text

        # A preset builds its own values, whatever the (locked) fields hold, and locks them.
        csrf = CSRF_PATTERN.search(custom.text).group(1)
        preset_a = client.post(
            "/lab/exercises/HO-1.2.1/build",
            data={"csrf_token": csrf, "preset": "A", "chunk_size": "60", "overlap": "1"},
            follow_redirects=True,
        )
        assert "size 25 · overlap 5 · " in preset_a.text
        assert '<option value="A" data-size="25" data-overlap="5" selected>' in preset_a.text
        assert re.search(r'name="chunk_size"[^>]* value="25" readonly', preset_a.text)

        csrf = CSRF_PATTERN.search(custom.text).group(1)
        unknown = client.post(
            "/lab/exercises/HO-1.2.1/build",
            data={"csrf_token": csrf, "preset": "C"},
            follow_redirects=True,
        )
        assert b'data-testid="ho121-error"' in unknown.content
        assert b"Choose preset A, B or Custom" in unknown.content
    finally:
        monkeypatch.delenv("BP_MODE", raising=False)
        get_settings.cache_clear()


def test_ho551_has_no_custom_chunk_settings(db, p01, monkeypatch) -> None:
    """D-01 is HO-1.2.1 only: HO-5.5.1 keeps preset B with no custom size or overlap."""
    from app.config import get_settings

    monkeypatch.setenv("BP_MODE", "rag")
    get_settings.cache_clear()
    try:
        client = TestClient(app)
        token = CSRF_PATTERN.search(client.get("/login").text).group(1)
        client.post("/login", data={"username": "p01", "password": SANDBOX_PASSWORD, "csrf_token": token})
        page = client.get("/lab/exercises/HO-5.5.1")
        assert page.status_code == 200
        assert b'data-testid="ho551-settings"' in page.content
        assert b'name="chunk_size"' not in page.content
        assert b'name="overlap"' not in page.content
        assert b'value="CUSTOM"' not in page.content
        assert b"use preset B for this exercise" not in page.content  # doc text, not repeated
        assert "Choose a chunk size and an overlap" not in page.text

        csrf = CSRF_PATTERN.search(page.text).group(1)
        rejected = client.post(
            "/lab/exercises/HO-5.5.1/build",
            data={"csrf_token": csrf, "preset": "CUSTOM", "chunk_size": "40", "overlap": "5"},
            follow_redirects=True,
        )
        assert rejected.status_code == 200
        assert b"Choose preset A or B" in rejected.content
        assert b'data-testid="ho551-built"' not in rejected.content
    finally:
        monkeypatch.delenv("BP_MODE", raising=False)
        get_settings.cache_clear()


def test_validate_settings_only_the_doc_rule() -> None:
    """D-12: whole words, size at least 1, overlap smaller than size; nothing else."""
    for size, overlap in [(42, 2), (7, 0), (7, 6), (1, 0), (130, 50), (100, 0), (25, 5)]:
        assert kb_index.validate_settings(size, overlap) == (size, overlap)
    for size, overlap in [(0, 0), (7, 7), (7, 8), (40, -1)]:
        with pytest.raises(ValueError):
            kb_index.validate_settings(size, overlap)
