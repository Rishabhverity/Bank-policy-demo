"""Guard for HO-6.5: the healthy assembled prompt must not change.

HO-6.5.3 pins the prompt version, and HO-6.5.4 and HO-8.3.1 compare against a baseline
taken with it. Seeded defects (IH, MT and any later pack) must change the prompt only
while their switch is on. If this test fails, a switch-off code path changed the healthy
prompt: move the change behind its switch, or bump the prompt version on purpose and
update GOLDEN with a note in the HO-6.5 plan.
"""

from __future__ import annotations

import pytest

from app.auth import SessionUser
from app.db import get_session_factory
from app.genai import pipeline, workspace
from app.models import RunRecord, User
from app.seed import seed_state

B01 = "A €5,000 international transfer sent yesterday is finally settled. Can it be cancelled?"
GOLDEN = "3aa708f752dfec19d9f7d108e99c0fc4338542634b96e06857fc3182557b207d"


@pytest.fixture(scope="module", autouse=True)
def seeded() -> None:
    seed_state("S0", participants=1)


def test_healthy_prompt_for_b01_is_unchanged() -> None:
    db = get_session_factory()()
    try:
        user = SessionUser.from_model(db.get(User, "USR-101"))
        workspace.reset_workspace(db, user, user.user_id)
        out = pipeline.ask(db, user, B01, request_id="t-golden", mode="rag")
        prompt = db.get(RunRecord, out["run_id"]).payload["prompt"]
        assert prompt["modifications"] == []
        assert prompt["sha256"] == GOLDEN, f"sha256 {prompt['sha256']}"
    finally:
        db.close()
