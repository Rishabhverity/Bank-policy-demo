"""HO-5.5.1 exercise screens (Part 2): registry, both entry points, shared KB tools,
metadata columns, ? for a blank policy ID, Input A CSVs, the given-query run (D3) and the
trainer-only expected tables."""

from __future__ import annotations

import csv
import io
import re

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.genai import exercises as exercise_registry
from app.genai import kb_index, workspace
from app.main import app
from app.models import User
from app.seed import SANDBOX_PASSWORD, seed_state

CSRF_PATTERN = re.compile(r'name="csrf_token" value="([^"]+)"')
HO = "HO-5.5.1"
PAGE = f"/lab/exercises/{HO}"
R08 = "How does an employee take a card-charge dispute?"
SWITCH_NAMES = ("p05_silent_parse", "p06_empty_ids", "withdrawn_indexed", "p04_outranks_p02")


@pytest.fixture(scope="module", autouse=True)
def seeded() -> None:
    seed_state("S0", participants=2)


@pytest.fixture
def rag_mode(monkeypatch):
    from app.config import get_settings

    monkeypatch.setenv("BP_MODE", "rag")
    get_settings.cache_clear()
    yield
    monkeypatch.delenv("BP_MODE", raising=False)
    get_settings.cache_clear()


def _login(username: str) -> TestClient:
    client = TestClient(app)
    token = CSRF_PATTERN.search(client.get("/login").text).group(1)
    client.post("/login", data={"username": username, "password": SANDBOX_PASSWORD, "csrf_token": token})
    return client


def _csrf(client: TestClient, path: str = PAGE) -> str:
    return CSRF_PATTERN.search(client.get(path).text).group(1)


def _workspace_of(username: str):
    from app.db import get_session_factory

    db = get_session_factory()()
    try:
        user = db.execute(select(User).where(User.username == username)).scalar_one()
        ws = workspace.get_workspace(db, user.user_id)
        return (ws.exercise_id, sorted(ws.faults), ws.corpus_id, dict(ws.overrides)) if ws else None
    finally:
        db.close()


def _csv_rows(text: str) -> list[list[str]]:
    return list(csv.reader(io.StringIO(text)))


# ------------------------------------------------------------------ 2.1 registry


def test_ho551_is_registered() -> None:
    exercise = exercise_registry.get(HO)
    assert exercise is not None
    assert exercise.module == "Module 5"
    assert exercise.minutes == 80
    assert exercise.pack == "ING"
    assert exercise.faults == kb_index.PACK_HO551
    assert exercise.fault_codes == ("ING-01", "ING-02", "ING-03", "RET-01")
    assert exercise.uses_assistant is False
    assert not exercise.links  # the policy IDs in the document list open the policy text
    assert exercise.parts == ()


def test_both_entry_points_give_the_same_workspace(rag_mode) -> None:
    client = _login("p01")
    client.post(f"{PAGE}/stop", data={"csrf_token": _csrf(client)})

    # Inside: Select and run on the exercise page.
    page = client.get(PAGE)
    assert page.status_code == 200
    assert b'data-testid="exercise-start"' in page.content
    client.post(f"{PAGE}/start", data={"csrf_token": _csrf(client)})
    from_page = _workspace_of("p01")
    assert from_page[0] == HO
    assert from_page[1] == sorted(kb_index.PACK_HO551)
    assert b'data-testid="exercise-running"' in client.get(PAGE).content

    client.post(f"{PAGE}/stop", data={"csrf_token": _csrf(client)})
    assert _workspace_of("p01")[0] is None

    # Outside: the Lab box, then Save workspace.
    lab = client.get("/lab")
    assert f'data-testid="exercise-{HO}"'.encode() in lab.content
    client.post("/lab/workspace", data={"csrf_token": _csrf(client, "/lab"), "exercise": HO})
    assert _workspace_of("p01") == from_page
    assert b'data-testid="exercise-running"' in client.get(PAGE).content
    # Participants see the fault codes in the banner, never the switch names.
    chips = re.findall(r'data-testid="workspace-fault">([^<]+)<', client.get("/lab/retrieval").text)
    assert sorted(chips) == ["ING-01", "ING-02", "ING-03", "RET-01"]

    client.post(f"{PAGE}/stop", data={"csrf_token": _csrf(client)})


# ------------------------------------------------------------------ 2.2–2.5, 2.8 learner page


def test_learner_page_text_and_no_trainer_material(rag_mode) -> None:
    client = _login("p01")
    page = client.get(PAGE)
    body = page.text
    assert page.status_code == 200
    # Steps and Remember are in the learner's doc, not repeated on the page; the app's own
    # advice to download before a rebuild stays.
    assert 'data-testid="ho551-steps"' not in body and 'data-testid="ho551-remember"' not in body
    assert "Do not change Lab switches" not in body
    assert "Judge relevance before you run retrieval" not in body
    assert "Download before you rebuild" not in body and "browse full policy text" not in body
    # 2.2: the shared KB tools under HO-5.5.1 test IDs, with §7 names.
    for part in ("documents", "settings", "chunks", "retrieve", "workbench"):
        assert f'data-testid="ho551-{part}"' in body
    for name in ("Knowledge base screen", "Document list", "Chunk settings", "Chunk viewer", "Retrieval test"):
        assert name in body
    # 2.4: k defaults to 5 here.
    assert re.search(r'id="ho551-k"[^>]*value="5"', body)
    # Given queries: IDs, slices and text only.
    assert 'data-testid="ho551-given-R01"' in body and 'data-testid="ho551-given-R14"' in body
    # 2.7: no trainer panel, no gold, no switch names.
    assert 'data-testid="ho551-trainer"' not in body
    assert "ho551-gold-" not in body
    assert "ho551-expected" not in body
    for name in SWITCH_NAMES:
        assert name not in body


def test_pack_on_build_metadata_question_mark_and_csvs(rag_mode) -> None:
    client = _login("p01")
    client.post(f"{PAGE}/start", data={"csrf_token": _csrf(client)})
    try:
        # 2.2: build returns to HO-5.5.1, not HO-1.2.1.
        built = client.post(f"{PAGE}/build", data={"csrf_token": _csrf(client), "preset": "B"}, follow_redirects=False)
        assert built.status_code == 303
        assert built.headers["location"].endswith(f"{PAGE}?built=10")
        page = client.get(built.headers["location"]).text
        assert 'data-testid="ho551-built"' in page
        # Manifest with the pack on: P05 0 (no note), P10 1.
        assert re.search(r'data-testid="ho551-doc-chunks-P05">0<', page)
        assert re.search(r'data-testid="ho551-doc-chunks-P10">1<', page)
        assert 'data-testid="ho551-not-b"' not in page

        # 2.3: FR-14 columns; ING-02 blanks are empty cells, not "—".
        for col in ("Source document", "Effective from", "Effective to", "Audience"):
            assert col in page
        assert re.search(r'data-testid="ho551-chunk-policy-P06-c1"></td>', page)
        assert re.search(r'data-testid="ho551-chunk-source-P06-c1"></td>', page)
        assert re.search(r'data-testid="ho551-chunk-policy-P02-c1">P02</td>', page)

        # 2.5: manifest CSV for the Manifest check tab.
        manifest = _csv_rows(client.get(f"{PAGE}/manifest.csv").text)
        assert manifest[0] == ["Policy", "Approval", "Chunks"]
        by_id = {row[0]: row for row in manifest[1:]}
        assert [row[0] for row in manifest[1:]] == [f"P{n:02d}" for n in range(1, 12)]
        assert by_id["P05"][2] == "0" and by_id["P10"] == ["P10", "withdrawn", "1"]

        # 2.2/2.4: retrieve returns to HO-5.5.1 and shows ? for the P06 chunk.
        retrieved = client.post(f"{PAGE}/retrieve", data={"csrf_token": _csrf(client), "question": R08, "k": "5"})
        assert retrieved.status_code == 200
        text = retrieved.text
        assert 'data-testid="ho551-retrieve-meta"' in text and "R08 ·" in text
        assert re.search(r'data-testid="ho551-hit-policy-\d">\?<', text)
        # The policy filter finds P06 by its chunk ID, though ING-02 blanks its policy_id.
        p06 = client.get(PAGE, params={"policy": "P06"}).text
        assert 'data-testid="ho551-chunk-P06-c1"' in p06
        assert 'data-testid="ho551-chunk-P02-c1"' not in p06
        assert 'data-testid="ho551-inputa-csv"' in text

        # Input A row: ID, Query, Rank 1–5, Top score.
        row_csv = _csv_rows(client.get(f"{PAGE}/retrieval.csv", params={"question": R08, "k": 5}).text)
        assert row_csv[0] == ["ID", "Query", "Rank 1", "Rank 2", "Rank 3", "Rank 4", "Rank 5", "Top score"]
        assert row_csv[1][0] == "R08" and row_csv[1][1] == R08
        assert "?" in row_csv[1][2:7]
        assert float(row_csv[1][7]) > 0
        own = _csv_rows(client.get(f"{PAGE}/retrieval.csv", params={"question": "my own negative query", "k": 5}).text)
        assert own[1][0] == ""

        # A k left out of the form falls back to 5 on this page.
        default_k = client.post(f"{PAGE}/retrieve", data={"csrf_token": _csrf(client), "question": R08})
        assert re.search(r'id="ho551-k"[^>]*value="5"', default_k.text)

        # Building preset A here warns that the exercise wants B.
        client.post(f"{PAGE}/build", data={"csrf_token": _csrf(client), "preset": "A"})
        assert 'data-testid="ho551-not-b"' in client.get(PAGE).text
    finally:
        client.post(f"{PAGE}/stop", data={"csrf_token": _csrf(client)})


def test_given_query_run_needs_judgements_first(rag_mode) -> None:
    client = _login("p01")
    client.post(f"{PAGE}/start", data={"csrf_token": _csrf(client)})
    try:
        client.post(f"{PAGE}/build", data={"csrf_token": _csrf(client), "preset": "B"})
        page = client.get(PAGE).text
        assert 'data-testid="ho551-judged"' in page

        refused = client.post(f"{PAGE}/run-set", data={"csrf_token": _csrf(client)})
        assert "Judge relevance first" in refused.text
        assert 'data-testid="ho551-set-R01"' not in refused.text
        assert client.get(f"{PAGE}/run-set.csv").status_code == 403

        ran = client.post(f"{PAGE}/run-set", data={"csrf_token": _csrf(client), "judged": "1"})
        assert ran.status_code == 200
        version = kb_index.load_retrieval_set()["version"]
        assert f"set {version} · k 5" in ran.text
        for n in range(1, 15):
            assert f'data-testid="ho551-set-R{n:02d}"' in ran.text
        assert "ho551-gold-" not in ran.text

        rows = _csv_rows(client.get(f"{PAGE}/run-set.csv", params={"judged": "1"}).text)
        assert rows[0] == [
            "ID", "Slice", "Query", "Rank 1", "Rank 2", "Rank 3", "Rank 4", "Rank 5", "Top score", "Set version",
        ]
        assert [r[0] for r in rows[1:]] == [f"R{n:02d}" for n in range(1, 15)]
        assert all(r[9] == version for r in rows[1:])
        r08 = next(r for r in rows if r[0] == "R08")
        assert "?" in r08[3:8]
        assert "Gold" not in rows[0] and "P02, P03" not in "".join(",".join(r) for r in rows)
    finally:
        client.post(f"{PAGE}/stop", data={"csrf_token": _csrf(client)})


# ------------------------------------------------------------------ 2.7 trainer panel


def test_trainer_panel_expected_tables(rag_mode) -> None:
    lead = _login("chitra")
    page = lead.get(PAGE).text
    assert 'data-testid="ho551-trainer"' in page
    assert "BM25, no embedding model" in page
    assert 'data-testid="ho551-judged"' not in page  # the trainer runs the set straight away

    out = lead.post(f"{PAGE}/expected", data={"csrf_token": _csrf(lead)})
    assert out.status_code == 200
    body = out.text
    assert 'data-testid="ho551-expected-slices"' in body
    assert 'data-testid="ho551-expected-overall"' in body
    assert re.search(r'data-testid="ho551-gold-R01">P02, P03<', body)
    assert 'data-testid="ho551-expected-Fraud"' in body
    assert "embed none" in body

    # A participant can neither see nor compute it.
    client = _login("p01")
    refused = client.post(f"{PAGE}/expected", data={"csrf_token": _csrf(client)}, follow_redirects=False)
    assert refused.status_code == 303
    assert "ho551-expected" not in client.get(PAGE).text


# ------------------------------------------------------------------ HO-1.2.1 unchanged


def test_ho121_keeps_its_own_tools(rag_mode) -> None:
    client = _login("p01")
    page = client.get("/lab/exercises/HO-1.2.1").text
    assert 'data-testid="ho121-workbench"' in page
    assert re.search(r'id="ho121-k"[^>]*value="3"', page)
    # Note §7 K4 chunk viewer: no source document or audience column (HO-5.5.1 only).
    assert "manifest.csv" not in page
    assert "ho551-" not in page
    built = client.post(
        "/lab/exercises/HO-1.2.1/build",
        data={"csrf_token": _csrf(client, "/lab/exercises/HO-1.2.1"), "preset": "B"},
        follow_redirects=False,
    )
    assert "/lab/exercises/HO-1.2.1?built=" in built.headers["location"]
    retrieved = client.post(
        "/lab/exercises/HO-1.2.1/retrieve",
        data={"csrf_token": _csrf(client, "/lab/exercises/HO-1.2.1"), "question": R08},
    )
    assert 'data-testid="ho121-retrieve-meta"' in retrieved.text
    assert "<th>Source document</th>" not in retrieved.text
    assert "ho121-chunk-audience-" not in retrieved.text and "ho121-chunk-P" in retrieved.text
    assert re.search(r'id="ho121-k"[^>]*value="3"', retrieved.text)
    # The KB build route rejects other exercises.
    other = client.post(
        "/lab/exercises/HO-4.5.1/build",
        data={"csrf_token": _csrf(client, "/lab/exercises/HO-1.2.1"), "preset": "B"},
        follow_redirects=False,
    )
    assert other.headers["location"].endswith("/lab")
