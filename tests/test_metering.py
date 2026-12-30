"""Model-usage metering for billing: every model call is recorded and billed to the
person who started it, failed attempts included, and the ledger survives resets."""

from __future__ import annotations

import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, func, select

from app.auth import SessionUser
from app.db import get_session_factory
from app.genai import fixtures, gateway, metering, multi, pipeline, probes, usage_report, workspace
from app.genai.agent import run as agent
from app.main import app
from app.models import LlmUsage, User
from app.seed import SANDBOX_PASSWORD, seed_state

Q = "A customer sent €5,000 internationally yesterday. The transaction shows settled. Can it still be cancelled?"


@pytest.fixture(scope="module", autouse=True)
def seeded() -> None:
    seed_state("S0", participants=2)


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
    return user


def usage_for(db, **where):
    stmt = select(LlmUsage)
    for key, value in where.items():
        stmt = stmt.where(getattr(LlmUsage, key) == value)
    return list(db.execute(stmt).scalars())


def test_answer_is_metered_and_attributed(db, p01) -> None:
    out = pipeline.ask(db, p01, Q, request_id="m-ask", mode="rag")
    rows = usage_for(db, run_id=out["run_id"])
    assert len(rows) == 1
    row = rows[0]
    assert row.user_id == "USR-101" and row.purpose == "ask" and row.call_type == "chat"
    assert row.prompt_tokens > 0 and row.completion_tokens > 0 and row.total_tokens == row.prompt_tokens + row.completion_tokens
    assert float(row.cost) > 0 and row.currency == "USD" and row.status == "ok"
    assert abs(row.at - datetime.now(timezone.utc)) < timedelta(minutes=5)  # real time, not the frozen clock


def test_validator_retry_meters_both_attempts(db, p01) -> None:
    workspace.save_workspace(db, p01, p01.user_id, faults=["RAG-14.truncated"])
    out = pipeline.ask(db, p01, Q, request_id="m-retry", mode="rag")
    assert len(usage_for(db, run_id=out["run_id"])) == 2


def test_agent_calls_billed_to_the_run_owner_including_after_approval(db, p01) -> None:
    record = agent.start(db, p01, "The customer wants the €5,000 sent yesterday (TRF-901001) back. Raise recovery if eligible and tell the customer.", request_id="m-agent", mode="agent")
    before = len(usage_for(db, run_id=record.run_id))
    trainer = SessionUser.from_model(db.get(User, "USR-003"))
    record = agent.approve(db, trainer, record, approved=True)  # approved by someone else
    rows = usage_for(db, run_id=record.run_id)
    assert len(rows) > before and {r.user_id for r in rows} == {"USR-101"}
    assert {r.purpose for r in rows} >= {"agent.plan", "agent.next_action"}


def test_multi_agent_calls_carry_the_run_id(db, p01) -> None:
    record = multi.start(db, p01, Q, pattern="debate", request_id="m-multi", mode="multi_agent")
    rows = usage_for(db, run_id=record.run_id)
    assert {r.purpose for r in rows} == {"multi.drafting-A", "multi.drafting-B"}
    assert {r.user_id for r in rows} == {"USR-101"}


def test_isolation_probe_never_bills_the_synthetic_user(db, p01) -> None:
    job = probes.start_isolation(db, p01, concurrent=True, request_id="m-iso", mode="rag")
    deadline = time.time() + 30
    while time.time() < deadline:
        db.expire_all()
        if pipeline.load_run(db, job).payload["status"] == "complete":
            break
        time.sleep(0.2)
    assert usage_for(db, user_id=probes.PROBE_USER_ID) == []
    assert len([r for r in usage_for(db, user_id="USR-101") if r.purpose == "isolation-probe"]) >= 3


def test_attempts_that_never_reach_the_model_are_recorded_at_zero_tokens(db) -> None:
    import uuid

    request_id = f"m-fail-{uuid.uuid4().hex[:8]}"  # the ledger is permanent: use a fresh id
    profile = {**workspace.base_profile(), "provider": "openai", "base_url": "http://127.0.0.1:9/v1", "model": "unreachable-model"}
    with metering.scope(user_id="USR-102", request_id=request_id, purpose="test-failure"):
        with pytest.raises(gateway.GatewayError):
            gateway.chat([{"role": "user", "content": "hello"}], profile)
    rows = usage_for(db, request_id=request_id)
    assert sorted(r.attempt for r in rows) == [1, 2]
    assert all(r.status == "error" and r.total_tokens == 0 and r.usage_source == "failed" for r in rows)


def test_ingestion_embeddings_are_platform_overhead(db) -> None:
    from app.genai.ingestion import SYSTEM_PRINCIPAL, ingest

    run = ingest(db, "depleted", embed=True)
    rows = usage_for(db, request_id=run.ingestion_id)
    assert rows and {r.user_id for r in rows} == {SYSTEM_PRINCIPAL} and rows[0].call_type == "embedding"
    ingest(db, "depleted", embed=False)


def test_lab_measurements_are_attributed(db, p01) -> None:
    from app.genai import evaluation
    from app.genai.ingestion import ingest

    ingest(db, "live", embed=True)
    workspace.save_workspace(db, p01, p01.user_id, overrides={"retrieval_strategy": "vector"})
    start = datetime.now(timezone.utc)
    evaluation.retrieval_eval(db, workspace.build_context(db, p01))
    rows = list(db.execute(select(LlmUsage).where(LlmUsage.at >= start, LlmUsage.call_type == "embedding")).scalars())
    assert rows and {r.user_id for r in rows} == {"USR-101"} and {r.purpose for r in rows} == {"embed.query"}
    workspace.reset_workspace(db, p01, p01.user_id)
    ingest(db, "live", embed=False)


def test_summary_matches_the_rows(db, p01) -> None:
    start, end, _ = usage_report.window(None, None)
    summary = {r["user_id"]: r for r in metering.summary(db, start=start, end=end)}
    total = db.execute(select(func.sum(LlmUsage.total_tokens)).where(LlmUsage.user_id == "USR-101", LlmUsage.at >= start, LlmUsage.at < end)).scalar_one()
    assert summary["USR-101"]["total_tokens"] == total
    assert usage_report.summary_csv(db, start, end).splitlines()[0].startswith("user_id,username,display_name,calls")


def test_reset_keeps_the_ledger(db) -> None:
    before = db.execute(select(func.count()).select_from(LlmUsage)).scalar_one()
    assert before > 0
    subprocess.run([sys.executable, "bp.py", "reset", "--state", "S0", "--participants", "2"], check=True, capture_output=True)
    db.expire_all()
    assert db.execute(select(func.count()).select_from(LlmUsage)).scalar_one() == before


def test_reset_drops_course_state_but_keeps_quotas_and_rules(db) -> None:
    """A reset is a fresh start: the HO-6.5 baseline and assignments and the readiness
    report point at runs it deletes, so they go too. Quotas and local rules stay."""
    import bp
    from app.models import LabSetting

    assert bp.kept_by_reset("local_rules", True) and not bp.kept_by_reset("local_rules", False)
    assert bp.kept_by_reset("quota:USR-101", False)
    for key in ("ho65.baseline.v1", "ho65.baseline.v1.prev", "ho65.assignments.HO-6.5.4", "readiness:last"):
        assert not bp.kept_by_reset(key, True)

    now = datetime.now(timezone.utc)
    stale = ("ho65.baseline.v1", "ho65.assignments.HO-6.5.3", "readiness:last")
    for key in (*stale, "quota:USR-999"):
        db.merge(LabSetting(key=key, value={"test": True}, updated_at=now, updated_by="test"))
    db.commit()
    subprocess.run([sys.executable, "bp.py", "reset", "--state", "S0", "--participants", "2"], check=True, capture_output=True)
    db.expire_all()
    try:
        assert all(db.get(LabSetting, key) is None for key in stale)
        assert db.get(LabSetting, "quota:USR-999") is not None
    finally:
        db.execute(delete(LabSetting).where(LabSetting.key == "quota:USR-999"))
        db.commit()


def _token(client: TestClient, username: str) -> dict[str, str]:
    token = client.post("/api/v1/auth/token", json={"username": username, "password": SANDBOX_PASSWORD}).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def test_participants_see_only_their_own_usage() -> None:
    client = TestClient(app)
    mine = client.get("/api/v1/lab/usage?user_id=USR-101", headers=_token(client, "p02")).json()
    assert {c["user_id"] for c in mine["candidates"]} <= {"USR-102"}
    everyone = client.get("/api/v1/lab/usage", headers=_token(client, "chitra")).json()
    assert "USR-101" in {c["user_id"] for c in everyone["candidates"]}


# ------------------------------------------------- failed attempts that consumed tokens


class _FlakyModel:
    """A local OpenAI-compatible endpoint that misbehaves in one chosen way."""

    def __init__(self, behaviour: str):
        import http.server
        import threading

        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):  # quiet
                pass

            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                if outer.behaviour == "http500":
                    self.send_response(500)
                    self.send_header("Content-Length", "5")
                    self.end_headers()
                    self.wfile.write(b"oops!")
                    return
                body = b"".join(
                    b'data: {"model":"flaky","choices":[{"delta":{"content":"' + word + b' "}}]}\n\n'
                    for word in (b"Settled", b"transfers", b"cannot", b"be", b"cancelled")
                )
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(body) + 5000))  # promise more than is sent
                self.end_headers()
                self.wfile.write(body)
                self.wfile.flush()
                self.close_connection = True  # drop the stream mid-answer

        self.behaviour = behaviour
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/v1"

    def close(self):
        self.server.shutdown()


def _flaky_call(behaviour: str):
    import uuid

    model = _FlakyModel(behaviour)
    request_id = f"m-{behaviour}-{uuid.uuid4().hex[:8]}"
    profile = {**workspace.base_profile(), "provider": "openai", "base_url": model.url, "model": "flaky"}
    try:
        with metering.scope(user_id="USR-102", request_id=request_id, purpose="test-failure"):
            with pytest.raises(gateway.GatewayError):
                gateway.chat([{"role": "user", "content": "Can a settled transfer be cancelled? " * 20}], profile)
    finally:
        model.close()
    return request_id


def test_an_interrupted_stream_bills_the_prompt_and_the_partial_answer(db) -> None:
    rows = usage_for(db, request_id=_flaky_call("dropped"))
    assert len(rows) == 2  # the first attempt and its retry
    for row in rows:
        assert row.status == "error" and row.usage_source == "failed-estimated"
        assert row.prompt_tokens > 100 and row.completion_tokens >= 5 and float(row.cost) > 0


def test_a_refused_request_costs_nothing(db) -> None:
    rows = usage_for(db, request_id=_flaky_call("http500"))
    assert rows and all(r.total_tokens == 0 and r.usage_source == "failed" for r in rows)


def test_embedding_calls_use_the_embedding_price(monkeypatch) -> None:
    from app.config import get_settings

    monkeypatch.setenv("BP_PRICE_EMBED_PER_1K", "0.01")
    get_settings.cache_clear()
    try:
        assert metering.cost(1000, 0, "embedding") == metering.cost(1000, 0, "chat") * 20
    finally:
        monkeypatch.delenv("BP_PRICE_EMBED_PER_1K")
        get_settings.cache_clear()


# --------------------------------------------------------------------------- quotas


def test_a_candidate_over_quota_is_refused_before_work_starts(db, p01) -> None:
    from app.services.errors import ServiceError

    metering.set_quota(db, "USR-101", daily=1, total=None, by="test")
    try:
        before = db.execute(select(func.count()).select_from(LlmUsage)).scalar_one()
        with pytest.raises(ServiceError) as refused:
            pipeline.ask(db, p01, Q, request_id="m-quota", mode="rag")
        assert refused.value.code == "QUOTA_EXCEEDED" and refused.value.status_code == 429
        assert db.execute(select(func.count()).select_from(LlmUsage)).scalar_one() == before  # no model call made
        status = metering.quota_status("USR-101", db)
        assert status["exceeded"] == "daily" and status["source"] == "override"
    finally:
        metering.set_quota(db, "USR-101", daily=None, total=None, by="test")
    assert metering.quota_status("USR-101", db)["exceeded"] is None


def test_quota_reached_mid_run_contains_the_answer(db, p01) -> None:
    """The gateway re-checks before every call, so a run that crosses the line stops."""
    used = metering.quota_status("USR-101", db)
    metering.set_quota(db, "USR-101", daily=None, total=10**12, by="test")
    try:
        with metering.scope(user_id="USR-101", enforce=False):
            metering.set_quota(db, "USR-101", daily=None, total=1, by="test")
            out = pipeline.ask(db, p01, Q, request_id="m-quota-mid", mode="rag")
        assert out["status"] == "contained" and "quota" in out["answer"].lower()
    finally:
        metering.set_quota(db, "USR-101", daily=None, total=None, by="test")
    assert used["exceeded"] is None


def test_quota_comes_from_the_environment_and_trainers_are_exempt(db, monkeypatch) -> None:
    from app.config import get_settings

    monkeypatch.setenv("BP_QUOTA_TOKENS_TOTAL", "1")
    get_settings.cache_clear()
    try:
        assert metering.quota_status("USR-101", db)["exceeded"] == "total"
        assert metering.quota_status("USR-003", db)["exempt"] is True  # chitra, team lead
        assert metering.quota_status(metering.SYSTEM, db)["exceeded"] is None
    finally:
        monkeypatch.delenv("BP_QUOTA_TOKENS_TOTAL")
        get_settings.cache_clear()


def test_quota_refusal_over_the_api_is_429(db, monkeypatch) -> None:
    from app.config import get_settings

    with metering.scope(user_id="USR-102", purpose="test"):
        gateway.chat([{"role": "user", "content": "hi"}], {**workspace.base_profile(), "provider": "stub"})
    metering.set_quota(db, "USR-102", daily=1, total=None, by="test")
    monkeypatch.setenv("BP_MODE", "rag")
    get_settings.cache_clear()
    try:
        client = TestClient(app)
        response = client.post("/api/v1/assistant/ask", json={"question": Q}, headers=_token(client, "p02"))
        assert response.status_code == 429 and response.json()["error"]["code"] == "QUOTA_EXCEEDED"
        assert client.get("/api/v1/lab/usage", headers=_token(client, "p02")).json()["quota"]["exceeded"] == "daily"
    finally:
        metering.set_quota(db, "USR-102", daily=None, total=None, by="test")
        monkeypatch.setenv("BP_MODE", "conventional")
        get_settings.cache_clear()
