"""HO-7.5.1 Replay through the validators (optional): unit level, model switched off.

The seeded gaps (pack VAL) live in the learner notebook's validator, not in the app. These
tests check the copied course files, the notebook replay (learner: R02, R03, R04), the
registry and both entry points, the files route and the Lab page.
"""

from __future__ import annotations

import hashlib
import json
import re
import sys
from unittest import mock
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.db import get_session_factory
from app.genai import exercises as exercise_registry
from app.genai import workspace
from app.main import app
from app.models import User
from app.seed import SANDBOX_PASSWORD, seed_state

CSRF_PATTERN = re.compile(r'name="csrf_token" value="([^"]+)"')
HO = "HO-7.5.1"
PAGE = f"/lab/exercises/{HO}"
ROOT = Path(__file__).resolve().parents[1]
HO751 = ROOT / "training" / "ho751"
LEARNER_NB = HO751 / "notebooks" / "HO-7.5.1_Validator_Replay_Notebook_Learner.ipynb"
COURSE_DIR = Path.home() / "Downloads" / "Bank policy Task 1.5.1" / "HO-7.5.1 Replay through the validators (optional)"

# sha256 of the course files (ClaudeV1.0); the copies must stay byte-identical.
COPIES = {
    "notebooks/HO-7.5.1_Validator_Replay_Notebook_Learner.ipynb": (
        "HO-7.5.1_Validator_Replay_Notebook_LearnerClaudeV1.0.ipynb",
        "74619824a3dc2dedb400d9f28583fe40f95b6e9d622b61264ff5dda7abc7a7b0",
    ),
    "input_a/HO-7.5.1_Input_A_Gap_Log.xlsx": (
        "HO-7.5.1_Input_A_Gap_LogClaudeV1.0.xlsx",
        "945f44eb0cbdfea106911c72ef2e32791851384e0bdd0225ed981fcf97c1c704",
    ),
}

# Learner notebook cell 1 (the recorded output set): each case's "expected" verdict.
EXPECTED = {
    "R01": "Valid",
    "R02": "Invalid",
    "R03": "Invalid",
    "R04": "Invalid",
    "R05": "Invalid",
    "R06": "Invalid",
    "R07": "Invalid",
    "R08": "Invalid",
    "R09": "Invalid",
    "R10": "Valid",
    "R11": "Invalid",
    "R12": "Undefined",
}


# ------------------------------------------------------------------ notebook helpers


def _cell(nb: dict, title: str) -> str:
    """The source of the code cell whose #@title starts with ``title``."""
    for cell in nb["cells"]:
        src = "".join(cell["source"])
        if cell["cell_type"] == "code" and src.startswith(f"#@title {title}"):
            return src
    raise AssertionError(f"no cell {title!r}")


def _load(path: Path) -> dict:
    """Run the notebook's cells 1 (recorded set) and 3 (validator) in a fresh namespace.

    pandas is only used by the replay table; a stand-in keeps the test independent of it.
    """
    nb = json.loads(path.read_text(encoding="utf-8"))
    ns: dict = {}
    saved = sys.modules.get("pandas")
    # Cell 1 ends by showing the set as a table (pd.set_option, pd.DataFrame): any call works.
    sys.modules["pandas"] = mock.MagicMock(name="pandas")
    try:
        exec(compile(_cell(nb, "1."), f"{path.name}:cell1", "exec"), ns)
        exec(compile(_cell(nb, "3."), f"{path.name}:cell3", "exec"), ns)
    finally:
        if saved is None:
            sys.modules.pop("pandas", None)
        else:
            sys.modules["pandas"] = saved
    return ns


def _gaps(ns: dict) -> set[str]:
    """Cell 4's gap rule: a case is a gap unless expected is Undefined or matches the verdict."""
    gaps = set()
    for case in ns["RECORDED"]:
        verdict, _reasons = ns["validate"](case["raw"], case["supplied"])
        if case["expected"] not in ("Undefined", verdict):
            gaps.add(case["id"])
    return gaps


# ------------------------------------------------------------------ course files and notebook replay


def test_recorded_set_is_r01_to_r12_with_expected_verdicts() -> None:
    recorded = _load(LEARNER_NB)["RECORDED"]
    assert {c["id"]: c["expected"] for c in recorded} == EXPECTED
    assert [c["id"] for c in recorded] == list(EXPECTED)


def test_learner_validator_gaps_are_r02_r03_r04() -> None:
    assert _gaps(_load(LEARNER_NB)) == {"R02", "R03", "R04"}


@pytest.mark.parametrize("rel", sorted(COPIES))
def test_copies_are_byte_identical_to_the_course_files(rel: str) -> None:
    course_name, digest = COPIES[rel]
    data = (HO751 / rel).read_bytes()
    assert hashlib.sha256(data).hexdigest() == digest
    source = COURSE_DIR / course_name
    if source.is_file():
        assert source.read_bytes() == data


# ------------------------------------------------------------------ registry and entry points


@pytest.fixture(scope="module")
def seeded() -> None:
    seed_state("S0", participants=2)


@pytest.fixture
def rag_mode(monkeypatch, seeded):
    """The Lab exercise pages need RAG mode; without it they answer 403."""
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


def _workspace_of(username: str) -> tuple:
    db = get_session_factory()()
    try:
        user = db.execute(select(User).where(User.username == username)).scalar_one()
        ws = workspace.get_workspace(db, user.user_id)
        return (ws.exercise_id, sorted(ws.faults), ws.corpus_id, dict(ws.overrides))
    finally:
        db.close()


def test_ho751_is_registered_with_no_faults() -> None:
    ex = exercise_registry.get(HO)
    assert ex is not None
    assert ex.title == "Replay through the validators (optional)"
    assert ex.module == "Module 7" and ex.minutes == 55
    assert ex.pack == "" and ex.faults == () and ex.parts == () and ex.overrides == {}
    assert ex.uses_assistant is False


def test_both_entry_points_give_the_healthy_workspace_and_reset_clears_it(rag_mode) -> None:
    client = _login("p01")

    # Inside: Select and run on the exercise page.
    client.post(f"{PAGE}/start", data={"csrf_token": _csrf(client)})
    from_page = _workspace_of("p01")
    assert from_page == (HO, [], "live", {})
    assert b'data-testid="exercise-running"' in client.get(PAGE).content

    client.post(f"{PAGE}/stop", data={"csrf_token": _csrf(client)})
    assert _workspace_of("p01")[0] is None

    # Outside: the Lab box, then Save workspace.
    assert f'data-testid="exercise-{HO}"'.encode() in client.get("/lab").content
    client.post("/lab/workspace", data={"csrf_token": _csrf(client, "/lab"), "exercise": HO})
    assert _workspace_of("p01") == from_page
    assert b'data-testid="exercise-running"' in client.get(PAGE).content

    # Reset to healthy baseline clears it.
    client.post("/lab/workspace", data={"csrf_token": _csrf(client, "/lab"), "action": "reset"})
    assert _workspace_of("p01") == (None, [], "live", {})
    assert b'data-testid="exercise-running"' not in client.get(PAGE).content


# ------------------------------------------------------------------ learner files (exercise docx, "What you need")


@pytest.mark.parametrize(
    "name,starts",
    [("input-a.xlsx", b"PK"), ("notebook.ipynb", b"{")],
)
def test_learner_files_are_served(rag_mode, name: str, starts: bytes) -> None:
    resp = _login("p01").get(f"{PAGE}/files/{name}")
    assert resp.status_code == 200
    assert resp.content.lstrip()[:2].startswith(starts)
    assert "attachment" in resp.headers["content-disposition"]


# ------------------------------------------------------------------ the Lab page


# Exercise docx (learner view), word for word; steps, what you will do, words, requirements
# and hand-in are in the doc, not on the page.
LEARNER_TEXT = (
    "Module: 7 Functional Testing: Output Post-Processing and Schema Validation · Time: 55 min (optional) · Level: H1 guided · Supports: LO-7.3.1, LO-7.4.1 · BO4",
    "Optional exercise",
    "This is a unit-level exercise. Your trainer may drop it when time is short.",
    "What you need",
    "The recorded output set (12 outputs), the validator code, and the replay. Colab or Jupyter.",
    "Remember",
    "Every gap found here is a defect that would otherwise reach users only when the model happens to produce that output.",
)

# Solution and Debrief docx (trainer card), word for word.
TRAINER_TEXT = (
    "Optional exercise: drop it when time is short. If dropped, still add post-processing rows to the evaluation specification from the theory.",
    "No app needed. The seeded gaps (pack VAL) are in the validator code in the learner notebook, not in the app (Seeded Defects Note, section 6.3). The recorded outputs are a course-team fixture.",
    "Timing: brief 5 min, work 45 min, debrief 5 min.",
    "2. Seeded gaps (verified by running the notebooks)",
    "A citation that was not supplied to the model is accepted",
    "An abstention with no policy_marker is accepted: the marker is required only on policy answers",
    "Marker required on every response",
    "Learner notebook replay: 3 gaps of 12 (R02, R03, R04). Solution notebook replay with the three checks added: 0 gaps of 12.",
    "worth a question to the product owner.",
    "4. Model gap log",
    "Type check: requires_escalation is a boolean",
    "None: ask for the allowed confidence values",
    "5. Model specification rows",
    "Outputs with an unsupplied citation rejected",
    "(All three: a text flag silently read as false, an invented citation, an unmarked abstention.)",
    "Who logged R12 as a requirements question rather than a gap?",
)


def _text(html: str) -> str:
    """Page text with tags removed and whitespace collapsed (entities unescaped)."""
    import html as html_mod

    return " ".join(html_mod.unescape(re.sub(r"<[^>]+>", " ", html)).split())


def test_learner_page_is_the_exercise_docx_and_has_no_trainer_material(rag_mode) -> None:
    page = _login("p01").get(PAGE)
    assert page.status_code == 200
    text = _text(page.text)
    for line in LEARNER_TEXT:
        assert line in text, line
    for link in ("ho751-notebook", "ho751-input-a"):
        assert f'data-testid="{link}"' in page.text
    # Not in the exercise docx.
    for added in ("no app needed", "No app needed", "brief 5", "Nothing to switch on"):
        assert added not in text, added
    # Trainer only: the card, seeded-gap IDs, the cases that show them, the counts.
    assert 'data-testid="ho751-trainer"' not in page.text
    for leak in ("VAL", "R02", "R03", "R04", "R12", "3 gaps", "0 gaps", "Vipul", "Timing:", "Solution"):
        assert leak not in text, leak


def test_trainer_page_has_the_solution_and_debrief_card(rag_mode) -> None:
    text = _text(_login("chitra").get(PAGE).text)
    for line in TRAINER_TEXT:
        assert line in text, line
