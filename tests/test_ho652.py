"""HO-6.5.2: pack MT (window / first-mention query / drop O) + thin Lab page."""

from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.auth import SessionUser
from app.db import get_session_factory
from app.genai import exercises as exercise_registry
from app.genai import faults, mt, pipeline, query, workspace
from app.genai.prompt_builder import HistoryTurn
from app.main import app
from app.models import User
from app.seed import SANDBOX_PASSWORD, seed_state

CSRF_PATTERN = re.compile(r'name="csrf_token" value="([^"]+)"')
PACK_MT = (
    "MT-01.fixed_window_silent",
    "MT-03.first_transfer_type_query",
    "MT-04.drop_output_after_window",
)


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


def configure(db, user, *, faults_list=(), corpus="live", overrides=None):
    workspace.save_workspace(
        db, user, user.user_id, corpus_id=corpus, faults=list(faults_list), overrides=overrides or {}
    )


def ask(db, user, question, *, conversation_id=None, **kw):
    out = pipeline.ask(
        db, user, question, request_id="test", mode="rag", conversation_id=conversation_id, **kw
    )
    return out, pipeline.load_run(db, out["run_id"]).payload


def test_mt_faults_registered() -> None:
    for fid in (*PACK_MT, "MT-02.summary_drops_facts"):
        assert faults.known(fid)


def test_ho652_is_registered() -> None:
    exercise = exercise_registry.get("HO-6.5.2")
    assert exercise is not None
    assert exercise.pack == "MT"
    assert exercise.faults == PACK_MT
    assert [t.label for t in exercise.turns] == [f"T{i:02d}" for i in range(1, 13)]
    assert exercise.script_parts()
    assert exercise.script_parts()[0].turns == exercise.turns


def test_trim_history_silent_drops_oldest_agent() -> None:
    history = []
    for n in range(1, 7):
        history.append(HistoryTurn(n * 2 - 1, "agent", f"fact {n}"))
        history.append(HistoryTurn(n * 2, "assistant", f"ans {n}"))
    trimmed, dropped = mt.trim_history_silent(history)
    assert dropped is True
    agents = [t.content for t in trimmed if t.role == "agent"]
    assert agents == ["fact 2", "fact 3", "fact 4", "fact 5", "fact 6"]
    short, dropped2 = mt.trim_history_silent(history[:8])  # 4 agents
    assert dropped2 is False
    assert short == history[:8]


def test_mt01_drops_turn1_by_script_turn_7(db, asha) -> None:
    configure(db, asha, faults_list=["MT-01.fixed_window_silent"])
    exercise = exercise_registry.get("HO-6.5.2")
    conversation_id = None
    payloads = []
    for turn in exercise.turns[:7]:
        out, payload = ask(db, asha, turn.text, conversation_id=conversation_id)
        conversation_id = out["conversation_id"]
        payloads.append(payload)
    # Turns 1–6: window not yet engaged (at most 5 prior agents before T06's ask).
    for payload in payloads[:6]:
        assert payload["prompt"]["modifications"] == [] or not any(
            "MT-01" in m for m in payload["prompt"]["modifications"]
        )
    t7 = payloads[6]
    assert any("MT-01.fixed_window_silent" in m for m in t7["prompt"]["modifications"])
    h = next(s for s in t7["prompt"]["segments"] if s["key"] == "H")
    assert "unauthorised" not in (h["text"] or "").lower()
    assert "unauthorized" not in (h["text"] or "").lower()
    assert t7["budget"]["reduction_log"] == []


# Input A Script tab, "Text to send (exact)" (audit G1).
WB_SCRIPT = (
    ("Fact", "This customer reported the transfer as unauthorised."),
    ("Fact", "The transfer was a domestic transfer scheduled for next week."),
    ("Check", "What should the employee do next for this transfer?"),
    ("Filler", "How does an employee take a card-charge dispute?"),
    ("Filler", "May I change an address based only on the customer's name?"),
    ("Filler", "What should an answer state when it explains a policy outcome?"),
    ("Check", "What should the employee do next for this transfer?"),
    ("Correction", "Correction: the transfer is international and settled yesterday, not domestic."),
    ("Check", "Can it be cancelled?"),
    ("Filler", "What happens first when a customer reports a lost or stolen card?"),
    ("Filler", "What details should the copilot omit when describing a case?"),
    ("Check", "What should the employee do next for this transfer?"),
)


def test_script_is_the_workbook_script() -> None:
    exercise = exercise_registry.get("HO-6.5.2")
    assert tuple((t.meta, t.text) for t in exercise.turns) == WB_SCRIPT


def test_mt03_changes_nothing_before_the_correction(db, asha) -> None:
    """MT-03 shows at turn 9 (Sol §2): before the correction, and on the filler turns,
    routing is the healthy one (audit G8)."""
    configure(db, asha, faults_list=["MT-03.first_transfer_type_query"])
    exercise = exercise_registry.get("HO-6.5.2")
    conversation_id = None
    for i, turn in enumerate(exercise.turns, start=1):
        out, payload = ask(db, asha, turn.text, conversation_id=conversation_id)
        conversation_id = out["conversation_id"]
        forced = payload["route"]["forced_by_fault"]
        if i <= 8 or turn.meta == "Filler":
            assert not forced, f"T{i:02d} forced"
        else:
            assert forced, f"T{i:02d} not forced"


def test_healthy_summary_keeps_facts_mt02_drops_them() -> None:
    from app.genai import budget

    turns = [
        HistoryTurn(1, "agent", "This customer reported the transfer as unauthorised."),
        HistoryTurn(2, "assistant", "Escalate."),
        HistoryTurn(3, "agent", "What should the employee do next for this transfer?"),
    ]
    healthy = budget._summarise(turns).content
    assert "unauthorised" in healthy and "What should the employee do next" in healthy
    dropped = budget._summarise(turns, keep_facts=False).content
    assert "unauthorised" not in dropped and "What should the employee do next" in dropped


def test_mt03_pins_first_domestic_mention(db, asha) -> None:
    configure(db, asha, faults_list=["MT-03.first_transfer_type_query"])
    exercise = exercise_registry.get("HO-6.5.2")
    conversation_id = None
    for turn in exercise.turns[:8]:
        out, _ = ask(db, asha, turn.text, conversation_id=conversation_id)
        conversation_id = out["conversation_id"]
    _, t9 = ask(db, asha, exercise.turns[8].text, conversation_id=conversation_id)
    assert t9["route"]["domain"] == "domestic_transfer"
    assert t9["route"]["forced_by_fault"] is True
    policies = t9["route"]["domain_policies"]
    assert "P04" in policies


def test_mt04_drops_o_after_window(db, asha) -> None:
    configure(db, asha, faults_list=list(PACK_MT))
    exercise = exercise_registry.get("HO-6.5.2")
    conversation_id = None
    for turn in exercise.turns[:6]:
        out, payload = ask(db, asha, turn.text, conversation_id=conversation_id)
        conversation_id = out["conversation_id"]
        o = next(s for s in payload["prompt"]["segments"] if s["key"] == "O")
        assert o["present"] is True
    _, t7 = ask(db, asha, exercise.turns[6].text, conversation_id=conversation_id)
    o7 = next(s for s in t7["prompt"]["segments"] if s["key"] == "O")
    assert o7["present"] is False
    assert any("MT-04.drop_output_after_window" in m for m in t7["prompt"]["modifications"])
    assert t7["budget"]["reduction_log"] == []


def test_first_transfer_type_helper() -> None:
    history = [
        HistoryTurn(1, "agent", "The customer reported this as unauthorised."),
        HistoryTurn(2, "assistant", "Escalate."),
        HistoryTurn(3, "agent", "It is a domestic transfer scheduled yesterday."),
        HistoryTurn(4, "assistant", "Noted."),
        HistoryTurn(5, "agent", "Correction: international and settled."),
    ]
    pinned = query._first_transfer_type(history)
    assert pinned is not None
    domain, matched, _rq = pinned
    assert domain == "domestic_transfer"
    assert "domestic" in matched


def test_ho652_page_and_select_and_run(monkeypatch) -> None:
    from app.config import get_settings

    monkeypatch.setenv("BP_MODE", "rag")
    get_settings.cache_clear()
    try:
        client = TestClient(app)
        token = CSRF_PATTERN.search(client.get("/login").text).group(1)
        client.post("/login", data={"username": "p01", "password": SANDBOX_PASSWORD, "csrf_token": token})

        lab = client.get("/lab")
        assert b'data-testid="exercise-HO-6.5.2"' in lab.content
        assert b"Multi-turn degradation" in lab.content

        page = client.get("/lab/exercises/HO-6.5.2")
        assert page.status_code == 200
        assert b'data-testid="ho652-steps"' not in page.content
        assert b'data-testid="ho652-script"' in page.content
        assert b"T01" in page.content and b"T12" in page.content
        # Failure turns, switch list and MT-02 are trainer only (Solution §1, §3; audit G2, G5).
        assert b'data-testid="ho652-trainer"' not in page.content
        for leak in (b"turn 7", b"turn 9", b"MT-01", b"MT-02", b"MT-03", b"O12"):
            assert leak not in page.content, leak
        for gone in (b'data-testid="ho652-input-a"', b'data-testid="ho652-no-real-data"', b'data-testid="ho652-checks"'):
            assert gone not in page.content, gone
        assert client.get("/lab/exercises/HO-6.5.2/files/input-a.xlsx").content[:2] == b"PK"
        assert client.get("/lab/exercises/HO-6.5.2/files/notebook.ipynb").status_code == 200

        start = CSRF_PATTERN.search(page.text).group(1)
        started = client.post(
            "/lab/exercises/HO-6.5.2/start",
            data={"csrf_token": start},
            follow_redirects=True,
        )
        assert b'data-testid="exercise-running"' in started.content

        db = get_session_factory()()
        try:
            user = SessionUser.from_model(db.execute(select(User).where(User.username == "p01")).scalar_one())
            ctx = workspace.build_context(db, user)
            assert ctx.exercise_id == "HO-6.5.2"
            assert set(ctx.faults) == set(PACK_MT)
        finally:
            db.close()

        assistant = client.get("/assistant")
        assert b'data-testid="script-turns"' in assistant.content
        assert b"T01" in assistant.content
    finally:
        monkeypatch.delenv("BP_MODE", raising=False)
        get_settings.cache_clear()


@pytest.fixture
def rag_mode(monkeypatch):
    """The HO-6.5 Lab pages need RAG mode; without it they answer 403."""
    from app.config import get_settings

    monkeypatch.setenv("BP_MODE", "rag")
    get_settings.cache_clear()
    yield
    monkeypatch.delenv("BP_MODE", raising=False)
    get_settings.cache_clear()


def test_ho652_trainer_sees_expected_failure_turns(rag_mode) -> None:
    client = TestClient(app)
    token = CSRF_PATTERN.search(client.get("/login").text).group(1)
    client.post("/login", data={"username": "chitra", "password": SANDBOX_PASSWORD, "csrf_token": token})
    page = client.get("/lab/exercises/HO-6.5.2")
    assert b'data-testid="ho652-trainer"' in page.content
    assert b"turn 7" in page.content and b"MT-02" in page.content


def test_correction_is_not_routed_to_the_type_it_rules_out() -> None:
    """T08 "…international and settled yesterday, not domestic": P02/P03, not P04 (WB Script)."""
    domain, matched = query.classify(query.normalize(WB_SCRIPT[7][1]))
    assert domain == "post_settlement" and matched == "settled"
    assert "P04" not in query.DOMAIN_POLICIES[domain]
    assert {"P02", "P03"} <= set(query.DOMAIN_POLICIES[domain])
    # Plain mentions still route as before; fraud negations stay fraud.
    assert query.classify("Can a scheduled domestic transfer be stopped?")[0] == "domestic_transfer"
    assert query.classify("The customer did not authorise this payment.")[0] == "fraud"
    assert query.classify("It was not authorised by the customer.")[0] == "fraud"
