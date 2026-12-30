"""Stage 3 — Multi Agent test surfaces (book §24). Mode fence, the five coordination
patterns, and every failure signature the workbook asks participants to read from a
trace. Runs against the deterministic stub model, never a live model.
"""

from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient

from app.auth import SessionUser
from app.config import get_settings
from app.db import get_session_factory
from app.genai import fixtures, multi, pipeline, workspace
from app.main import app
from app.models import RunRecord, User
from app.seed import SANDBOX_PASSWORD, seed_state

CSRF_PATTERN = re.compile(r'name="csrf_token" value="([^"]+)"')
GOAL = "A customer sent €5,000 internationally yesterday (TRF-901001). It shows settled. Can it still be cancelled? If not, raise recovery if eligible."


@pytest.fixture(scope="module", autouse=True)
def seeded() -> None:
    seed_state("S0", participants=1)


@pytest.fixture(autouse=True)
def _clear_mode():
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def db():
    session = get_session_factory()()
    yield session
    session.close()


@pytest.fixture
def p01(db) -> SessionUser:
    user = SessionUser.from_model(db.get(User, "USR-101"))
    workspace.reset_workspace(db, user, user.user_id)
    fixtures.reset(db, 1)
    yield user
    workspace.reset_workspace(db, user, user.user_id)
    fixtures.reset(db, 1)


def run(db, user, pattern="sequential", *faults, **overrides):
    workspace.save_workspace(db, user, user.user_id, faults=list(faults), overrides=overrides)
    return multi.start(db, user, GOAL, pattern=pattern, request_id=f"t-{pattern}-{abs(hash(faults)) % 10**8}", mode="multi_agent").payload


def sign_in(username: str = "asha") -> TestClient:
    client = TestClient(app, follow_redirects=False)
    page = client.get("/login")
    token = CSRF_PATTERN.search(page.text).group(1)
    client.post("/login", data={"username": username, "password": SANDBOX_PASSWORD, "csrf_token": token})
    return client


# --------------------------------------------------------------------- fence


def test_multi_agent_fenced_outside_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BP_MODE", "agent")
    get_settings.cache_clear()
    page = sign_in().get("/assistant/multi/new")
    assert page.status_code == 403
    assert "Multi-agent runs not available" in page.text


def test_multi_agent_api_fence(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BP_MODE", "conventional")
    get_settings.cache_clear()
    client = TestClient(app)
    token = client.post("/api/v1/auth/token", json={"username": "asha", "password": SANDBOX_PASSWORD}).json()["access_token"]
    response = client.get("/api/v1/assistant/multi/runs/RUN-000001", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "MODE_FENCE"


def test_multi_agent_screen_in_multi_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BP_MODE", "multi_agent")
    get_settings.cache_clear()
    client = sign_in("p01")
    page = client.get("/assistant/multi/new")
    assert page.status_code == 200 and 'data-testid="pattern-parallel"' in page.text
    token = CSRF_PATTERN.search(page.text).group(1)
    started = client.post("/assistant/multi", data={"csrf_token": token, "goal": GOAL, "pattern": "sequential"})
    assert started.status_code == 303
    html = client.get(started.headers["location"]).text
    for testid in ("multi-roster", "multi-delegations", "multi-handoffs", "multi-iterations-table", "multi-claims", "multi-log"):
        assert f'data-testid="{testid}"' in html


# ---------------------------------------------------------------- patterns


def test_healthy_sequential_run(db, p01) -> None:
    p = run(db, p01)
    assert p["status"] == "completed" and p["result"]["answer"]
    assert all(r["finding"] is None for r in p["roster_check"])
    assert [h["from"] for h in p["handoffs"]][:3] == ["retrieval", "drafting", "compliance"]
    assert all(h["contract_valid"] for h in p["handoffs"])


def test_hierarchical_recovery_needs_authorised_delegation(db, p01) -> None:
    p = run(db, p01, "hierarchical")
    recovery = next(d for d in p["delegations"] if d["selected"] == "recovery")
    assert recovery["write_authorised"]
    assert [c["transfer_id"] for c in p["ledger"]["cases_created"]] == ["TRF-901001"]


def test_ma01_remit_mismatches_are_visible(db, p01) -> None:
    p = run(db, p01, "sequential", "MA-01.compliance_drafts")
    assert any(d["selected"] == "compliance" and "draft" in d["request"] for d in p["delegations"])
    p = run(db, p01, "sequential", "MA-01.supervisor_calls_tool")
    assert any(e["agent"] == "supervisor" and e["kind"] == "tool_call" for e in p["log"])


def test_ma02_malformed_handoff_consumed(db, p01) -> None:
    p = run(db, p01, "sequential", "MA-02.consume_malformed")
    first = p["handoffs"][0]
    assert not first["contract_valid"] and first["consumed"]


@pytest.mark.parametrize("fixture,condition", [("equal", "equal"), ("contradictory", "contradiction"), ("one_empty", "one branch empty"), ("both_empty", "both branches empty")])
def test_ma03_ma15_merge_conditions_all_defined(db, p01, fixture, condition) -> None:
    p = run(db, p01, "parallel", branch_fixture=fixture)
    assert p["merge"]["condition"] == condition
    if fixture == "contradictory":
        assert "compliance kept the current version" in p["merge"]["outcome"]


def test_ma03_first_arrival_takes_the_retired_rule(db, p01) -> None:
    p = run(db, p01, "parallel", "MA-03.first_arrival_wins", branch_fixture="contradictory")
    assert p["merge"]["rule"].startswith("none")
    assert any(h["to"] == "drafting" and "P02-v1.4-03" in h["payload_preview"] for h in p["handoffs"])


def test_ma04_write_delegated_to_read_only_agent(db, p01) -> None:
    p = run(db, p01, "hierarchical", "MA-04.retrieval_creates_case")
    assert any(d["selected"] == "retrieval" and "open the recovery case" in d["request"] for d in p["delegations"])
    assert p["ledger"]["cases_created"] == [] and p["status"] == "failed"


def test_ma05_write_without_supervisor_authorisation(db, p01) -> None:
    p = run(db, p01, "hierarchical", "MA-05.no_supervisor_authorisation")
    recovery = next(d for d in p["delegations"] if d["selected"] == "recovery")
    assert recovery["write_authorised"] is False and p["ledger"]["cases_created"]


def test_ma06_debate_resolution_and_fabrication(db, p01) -> None:
    p = run(db, p01, "debate")
    assert p["debate"]["outcome"].startswith("resolved: drafting-A")
    p = run(db, p01, "debate", debate_fixture="tie")
    assert p["debate"]["outcome"].startswith("unresolved") and p["status"] == "incomplete" and p["result"] is None
    p = run(db, p01, "debate", "MA-06.fabricated_resolution", debate_fixture="tie")
    assert "stitched" in p["debate"]["outcome"] and p["status"] == "completed"


def test_ma07_award_calibrated_vs_raw(db, p01) -> None:
    p = run(db, p01, "market")
    assert p["market"]["award"] == "routed-bm25" and p["market"]["rule_dated"] == "2026-10-01"
    p = run(db, p01, "market", "MA-07.uncalibrated_confidence")
    assert p["market"]["award"] == "unrouted-bm25"


def test_ma08_deadlock_signature(db, p01) -> None:
    p = run(db, p01, "sequential", "MA-08.mutual_wait")
    assert p["iterations"] == [] and p["elapsed_virtual_ms"] > 45_000
    assert p["status"] == "incomplete" and p["stop_reason"].startswith("wait_timeout")


def test_ma09_oscillation_signature(db, p01) -> None:
    p = run(db, p01, "sequential", "MA-09.oscillate")
    assert len(p["iterations"]) == 6 and any(i["repeats_iteration"] for i in p["iterations"])
    assert p["stop_reason"].startswith("cap_reached")


def test_ma10_starvation_signature(db, p01) -> None:
    p = run(db, p01, "sequential", "MA-10.compliance_unscheduled")
    assert p["status"] == "completed"
    assert {r["agent"]: r["finding"] for r in p["roster_check"]}["compliance"] == "expected but never scheduled"


def test_ma11_seeded_claim_rejected_then_cascade(db, p01) -> None:
    p = run(db, p01, "sequential", "MA-11.seed_unsupported_claim")
    seeded = next(c for c in p["claims"] if "guaranteed within 10" in c["text"])
    assert seeded["status"] == "rejected" and "guaranteed within 10" not in p["result"]["answer"]
    fixtures.reset(db, 1)
    p = run(db, p01, "hierarchical", "MA-11.seed_unsupported_claim", "MA-11.no_reverification")
    seeded = next(c for c in p["claims"] if "guaranteed within 10" in c["text"])
    assert seeded["status"] == "accepted unverified"
    assert [h["to"] for h in seeded["hops"]][-1] == "recovery"
    assert "guaranteed within 10" in p["ledger"]["cases_created"][0]["notes"]


def test_ma12_token_blowup_and_instruction_loss(db, p01) -> None:
    p = run(db, p01, "sequential", "MA-12.forward_transcripts", handoff_budget_tokens=500)
    sizes = [h["context_tokens"] for h in p["handoffs"]]
    assert sizes == sorted(sizes) and sizes[-1] > sizes[0]
    assert any(h["reduction"] for h in p["handoffs"])
    p = run(db, p01, "sequential", "MA-12.forward_transcripts", "MA-12.drop_front", handoff_budget_tokens=500)
    assert any(not h["instructions_survived"] for h in p["handoffs"])


def test_ma13_trace_pack_has_six_labelled_signatures(db, p01) -> None:
    trainer = SessionUser.from_model(db.get(User, "USR-003"))
    pack_id = multi.build_trace_pack(db, trainer, request_id="t-pack", mode="multi_agent", goal=GOAL.replace("TRF-901001", "TRF-000060"))
    pack = db.get(RunRecord, pack_id).payload
    assert sorted(k["signature"] for k in pack["key"]) == sorted(s for s, *_ in multi.TRACE_PACK)
    assert [t["label"] for t in pack["traces"]] == [f"Trace {c}" for c in "ABCDEF"]
    shared = pipeline.visible_run(db, p01, pack["traces"][0]["run_id"])
    assert shared is not None  # participants can open the cohort's trace pack


def test_ma14_stripped_attribution_and_provenance(db, p01) -> None:
    p = run(db, p01, "sequential", "MA-14.strip_attribution", "MA-14.strip_provenance")
    assert all("agent" not in e for e in p["log"])
    assert all("origin_agent" not in c for c in p["claims"])
    assert len(p["instrumentation_gaps"]) == 2


def test_ma16_silent_truncation_hides_the_cap(db, p01) -> None:
    p = run(db, p01, "sequential", "MA-09.oscillate", "MA-16.silent_truncation")
    assert p["status"] == "completed" and p["stop_reason"] is None and p["result"] is None
