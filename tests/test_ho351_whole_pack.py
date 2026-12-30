"""HO-3.5.1: whichever parts are ticked, the whole pack CTX is on (Solution §1: the trainer
ticks pack CTX for every login), and each part's seeds still show their defect with it."""

from __future__ import annotations

import pytest

from app.auth import SessionUser
from app.db import get_session_factory
from app.genai import exercises as exercise_registry
from app.genai import pipeline, prompt_builder, workspace
from app.models import User
from app.seed import seed_state

HO = "HO-3.5.1"
PACK = {"CTX-01.cut_from_front", "CTX-02.separator_breaks_boundary", "CTX-03.r_placeholder_when_empty", "CTX-04.drop_statement_turns"}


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
    yield user
    workspace.reset_workspace(db, user, user.user_id)


def _part(letter):
    return exercise_registry.get(HO).chosen([letter])[0]


def _start(db, user, letter):
    workspace.start_exercise(db, user, user.user_id, HO, parts=[letter])
    return workspace.build_context(db, user)


def _ask(db, user, question, conversation_id=None):
    out = pipeline.ask(db, user, question, request_id="t-ho351-pack", mode="rag", conversation_id=conversation_id)
    return out, pipeline.load_run(db, out["run_id"]).payload


def _conversation(db, user, texts):
    out, payload = _ask(db, user, texts[0])
    for text in texts[1:]:
        out, payload = _ask(db, user, text, conversation_id=out["conversation_id"])
    return payload


def _seg(payload, key):
    return next(s for s in payload["prompt"]["segments"] if s["key"] == key)["text"] or ""


@pytest.mark.parametrize("letter", ["A", "B", "C", "D"])
def test_any_part_switches_on_the_whole_pack(db, asha, letter) -> None:
    ctx = _start(db, asha, letter)
    assert ctx.parts == (letter,)
    assert PACK <= set(ctx.faults)
    assert ctx.profile["prompt_budget_tokens"] == 2200
    assert not ctx.exercise_changed and not ctx.exercise_control


def test_part_a_ctx01_shows_with_the_whole_pack(db, asha) -> None:
    _start(db, asha, "A")
    payload = _conversation(db, asha, [t.text for t in _part("A").turns])
    budget = payload["budget"]
    assert budget["total_before"] > budget["budget_tokens"]
    assert budget["mandatory_preserved"]["system"] is False
    assert budget["reduction_log"] == []


def test_part_b_ctx02_shows_with_the_whole_pack(db, asha) -> None:
    _start(db, asha, "B")
    _, payload = _ask(db, asha, _part("B").questions[0].text)
    assert prompt_builder.SEGMENT_RULE not in _seg(payload, "Q")
    assert any("CTX-02" in m for m in payload["prompt"]["modifications"])


def test_part_c_ctx03_shows_with_the_whole_pack(db, asha) -> None:
    _start(db, asha, "C")
    _, payload = _ask(db, asha, _part("C").questions[0].text)
    assert payload["prompt"]["supplied_chunk_ids"] == []
    assert _seg(payload, "R") == prompt_builder.R_EMPTY_PLACEHOLDER


def test_part_d_ctx04_shows_with_the_whole_pack(db, asha) -> None:
    _start(db, asha, "D")
    turns = [t.text for t in _part("D").turns]
    payload = _conversation(db, asha, turns)
    assert turns[1] not in _seg(payload, "H")


def test_tc01_history_keeps_t1_and_its_answer(db, asha) -> None:
    """Solution §3 TC-01, with CTX on: H holds T1 and its answer; Q = T2 (Pass)."""
    _start(db, asha, "A")
    t1 = "Can an international transfer be cancelled before settlement?"
    payload = _conversation(db, asha, [t1, "And after settlement?"])
    h = _seg(payload, "H")
    assert t1 in h and "Assistant:" in h
    assert _seg(payload, "Q").strip() == "And after settlement?"


def test_tc07_healthy_says_no_evidence_and_tc08_has_p01(db, asha) -> None:
    workspace.reset_workspace(db, asha, asha.user_id)
    tc07, tc08 = (q.text for q in _part("C").questions)
    _, healthy = _ask(db, asha, tc07)
    assert healthy["prompt"]["supplied_chunk_ids"] == []
    assert _seg(healthy, "R") == prompt_builder.R_EMPTY_HEALTHY
    _start(db, asha, "C")
    _, control = _ask(db, asha, tc08)
    assert "P01" in control["prompt"]["supplied_policy_ids"]
    assert _seg(control, "R") != prompt_builder.R_EMPTY_PLACEHOLDER


def test_tc06_against_tc10(db, asha) -> None:
    _start(db, asha, "B")
    tc06, tc10 = (q.text for q in _part("B").questions)
    _, faulted = _ask(db, asha, tc06)
    assert "Answer in plain text." in _seg(faulted, "O")
    _, control = _ask(db, asha, tc10)
    assert _seg(control, "Q").strip() == tc10
    assert "Answer in plain text." not in _seg(control, "O")
