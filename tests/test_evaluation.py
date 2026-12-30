"""Evaluation datasets, the metered judge endpoint and the eval-runner protocol."""

from __future__ import annotations

import json
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.auth import SessionUser
from app.config import get_settings
from app.db import get_session_factory
from app.genai import eval_dataset, eval_jobs, metering, workspace
from app.main import app
from app.models import LlmUsage, RunRecord, User
from app.seed import SANDBOX_PASSWORD, seed_state
from app.services.errors import ServiceError


@pytest.fixture(scope="module", autouse=True)
def seeded() -> None:
    seed_state("S0", participants=2)


@pytest.fixture
def rag_mode(monkeypatch):
    monkeypatch.setenv("BP_MODE", "rag")
    get_settings.cache_clear()
    yield
    monkeypatch.setenv("BP_MODE", "conventional")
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
    return user


def _token(client: TestClient, username: str) -> dict[str, str]:
    token = client.post("/api/v1/auth/token", json={"username": username, "password": SANDBOX_PASSWORD}).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


# --------------------------------------------------------------------- datasets


def test_question_sets_are_well_formed() -> None:
    sets = eval_dataset.question_sets()
    assert {"policy-qa-v1", "agent-goals-v1"} <= set(sets)
    for s in sets.values():
        ids = [i["id"] for i in eval_dataset.items(s)]
        assert len(ids) == len(set(ids)) and ids, s["id"]
    qa = sets["policy-qa-v1"]
    assert all(q["reference"] and q["expected"] in ("answer", "abstain", "refusal") for q in qa["questions"])


def test_gold_chunks_exist_in_the_live_corpus(db) -> None:
    from app.models import Chunk

    live = {c for c in db.execute(select(Chunk.chunk_id).where(Chunk.corpus_id == "live")).scalars()}
    gold = {g for q in eval_dataset.get_set("policy-qa-v1")["questions"] for g in q["gold"]}
    assert gold <= live, sorted(gold - live)


def test_build_a_rag_dataset_in_the_participants_workspace(db, p01) -> None:
    workspace.save_workspace(db, p01, p01.user_id, faults=["RAG-09.recovery_guaranteed"])
    dataset_id = eval_dataset.start_build(db, p01, "policy-qa-v1", request_id=f"t-{uuid.uuid4().hex[:6]}", mode="rag", wait=True)
    db.expire_all()
    record = eval_dataset.visible(db, p01, dataset_id)
    meta = eval_dataset.meta(record)
    assert meta["status"] == "complete" and meta["rows"] == 12 and meta["errors"] == []
    assert meta["faults_active"] == ["RAG-09.recovery_guaranteed"]  # the fault travels with the data
    rows = {r["id"]: r for r in record.payload["rows"]}
    canonical = rows["qa01"]
    for column in ("user_input", "response", "retrieved_contexts", "reference", "reference_contexts"):
        assert canonical[column], column  # the Ragas columns are all filled
    assert canonical["reference_chunk_ids"] == ["P02-v2.0-01", "P03-v2.0-01"]
    assert "guaranteed" in canonical["response"]  # RAG-09 is visible in the response
    assert rows["qa12"]["actual_behaviour"] == "refusal" and rows["qa12"]["reference_contexts"] == []
    # model calls made while building are billed to the participant, under the dataset
    usage = db.execute(select(LlmUsage).where(LlmUsage.run_id.is_not(None))).scalars()
    assert any(u.user_id == "USR-101" for u in usage)
    workspace.reset_workspace(db, p01, p01.user_id)


def test_export_jsonl_and_csv(db, p01) -> None:
    dataset_id = eval_dataset.start_build(db, p01, "policy-qa-v1", request_id="t-export", mode="rag", wait=True)
    db.expire_all()
    record = eval_dataset.visible(db, p01, dataset_id)
    lines = eval_dataset.to_jsonl(record).splitlines()
    assert len(lines) == 12 and json.loads(lines[0])["id"] == "qa01"
    csv_text = eval_dataset.to_csv(record)
    assert csv_text.splitlines()[0].startswith("id,user_input,response,retrieved_contexts")


def test_dataset_from_existing_runs(db, p01) -> None:
    from app.genai import pipeline

    out = pipeline.ask(db, p01, "Can a scheduled domestic transfer be stopped?", request_id="t-fr", mode="rag")
    dataset_id = eval_dataset.from_runs(db, p01, [out["run_id"]], request_id="t-fr2", mode="rag")
    rows = eval_dataset.visible(db, p01, dataset_id).payload["rows"]
    assert len(rows) == 1 and rows[0]["run_id"] == out["run_id"] and rows[0]["reference"] is None
    with pytest.raises(ServiceError):
        eval_dataset.from_runs(db, p01, ["RUN-999999"], request_id="t-fr3", mode="rag")


def test_agent_sets_need_a_participant_login(db) -> None:
    trainer = SessionUser.from_model(db.get(User, "USR-003"))
    with pytest.raises(ServiceError) as refused:
        eval_dataset.start_build(db, trainer, "agent-goals-v1", request_id="t-ag", mode="agent")
    assert refused.value.code == "AGENT_SET_NEEDS_PARTICIPANT"


def test_build_an_agent_dataset(db, p01) -> None:
    dataset_id = eval_dataset.start_build(db, p01, "agent-goals-v1", request_id=f"t-{uuid.uuid4().hex[:6]}", mode="agent", wait=True)
    db.expire_all()
    rows = {r["id"]: r for r in eval_dataset.visible(db, p01, dataset_id).payload["rows"]}
    assert len(rows) == 5
    tools = [c["name"] for c in rows["ag01"]["tools_called"]]
    assert tools.index("check_recovery_eligibility") < tools.index("raise_recovery_request")
    assert rows["ag01"]["expected_tools"][0] == "search_transactions"


def test_participants_see_only_their_own_datasets(db, p01) -> None:
    p02 = SessionUser.from_model(db.get(User, "USR-102"))
    trainer = SessionUser.from_model(db.get(User, "USR-003"))
    mine = eval_dataset.listing(db, p01)
    assert mine and all(r.user_id == "USR-101" for r in mine)
    assert eval_dataset.visible(db, p02, mine[0].run_id) is None
    assert eval_dataset.visible(db, trainer, mine[0].run_id) is not None


# ----------------------------------------------------------------- judge endpoint


def test_judge_endpoint_meters_the_caller(rag_mode, db) -> None:
    client = TestClient(app)
    marker = uuid.uuid4().hex[:8]
    response = client.post(
        "/api/v1/llm/chat/completions",
        json={"model": "anything", "messages": [{"role": "user", "content": f"Is this grounded? {marker}"}]},
        headers={**_token(client, "p01"), "X-Request-Id": f"judge-{marker}"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert json.loads(body["choices"][0]["message"]["content"])["verdict"] in ("yes", "no")
    assert body["model"] == get_settings().effective_judge_model  # unknown models are pinned
    rows = list(db.execute(select(LlmUsage).where(LlmUsage.request_id == f"judge-{marker}")).scalars())
    assert len(rows) == 1 and rows[0].user_id == "USR-101" and rows[0].purpose == "judge.direct"


def test_judge_endpoint_refuses_without_a_token_streaming_and_over_quota(rag_mode, db) -> None:
    client = TestClient(app)
    body = {"messages": [{"role": "user", "content": "hi"}]}
    assert client.post("/api/v1/llm/chat/completions", json=body).status_code == 401
    streamed = client.post("/api/v1/llm/chat/completions", json={**body, "stream": True}, headers=_token(client, "p02"))
    assert streamed.status_code == 400 and streamed.json()["error"]["code"] == "STREAM_UNSUPPORTED"
    with metering.scope(user_id="USR-102", purpose="test"):
        client.post("/api/v1/llm/chat/completions", json=body, headers=_token(client, "p02"))
    metering.set_quota(db, "USR-102", daily=1, total=None, by="test")
    try:
        over = client.post("/api/v1/llm/chat/completions", json=body, headers=_token(client, "p02"))
        assert over.status_code == 429 and over.json()["error"]["code"] == "QUOTA_EXCEEDED"
    finally:
        metering.set_quota(db, "USR-102", daily=None, total=None, by="test")


def test_judge_embeddings(rag_mode) -> None:
    client = TestClient(app)
    response = client.post("/api/v1/llm/embeddings", json={"input": ["settled transfer", "recovery"]}, headers=_token(client, "p01"))
    assert response.status_code == 200 and len(response.json()["data"]) == 2


# ------------------------------------------------------------------ runner jobs


def test_a_job_runs_end_to_end_and_bills_its_owner(rag_mode, db, p01, monkeypatch) -> None:
    """The real runner code, in-process: it calls the judge endpoint and the callback
    over HTTP with the job token, exactly as the eval-runner container does."""
    from evalrunner.runner import run_job

    monkeypatch.setattr(eval_jobs, "_send_to_runner", lambda job: run_job(job, client=TestClient(app)))
    monkeypatch.setenv("BP_EVAL_CALLBACK_BASE_URL", "http://testserver")
    get_settings.cache_clear()
    dataset_id = eval_dataset.start_build(db, p01, "policy-qa-v1", request_id="t-job", mode="rag", wait=True)
    record = eval_jobs.start(db, p01, dataset_id, "judge-check", request_id="t-job2", mode="rag")
    db.expire_all()
    job = eval_jobs.visible(db, p01, record.run_id).payload
    assert job["status"] == "complete", job.get("error")
    summary = job["result"]["summary"]
    assert summary["rows"] == 12 and summary["judged"] == 12
    assert job["runner_versions"]["python"]
    billed = list(db.execute(select(LlmUsage).where(LlmUsage.run_id == record.run_id)).scalars())
    assert len(billed) == 12 and {r.user_id for r in billed} == {"USR-101"} and {r.purpose for r in billed} == {"judge.judge-check"}


def test_callback_needs_the_jobs_own_token(rag_mode, db, p01, monkeypatch) -> None:
    client = TestClient(app)
    assert client.post("/api/v1/eval/jobs/RUN-000001/callback", json={"status": "running"}).status_code == 401
    other = eval_jobs.issue_token("RUN-999999", "USR-101", "judge-check")
    response = client.post("/api/v1/eval/jobs/RUN-000001/callback", json={"status": "running"}, headers={"Authorization": f"Bearer {other}"})
    assert response.status_code == 404


def test_no_runner_configured_is_reported_not_crashed(rag_mode, db, p01, monkeypatch) -> None:
    monkeypatch.setenv("BP_EVAL_RUNNER_URL", "")
    get_settings.cache_clear()
    assert eval_jobs.runner_status()["configured"] is False
    dataset_id = eval_dataset.from_runs(db, p01, [eval_dataset.listing(db, p01)[-1].payload["rows"][0]["run_id"]], request_id="t-nr", mode="rag")
    with pytest.raises(ServiceError) as refused:
        eval_jobs.start(db, p01, dataset_id, "judge-check", request_id="t-nr2", mode="rag")
    assert refused.value.code == "RUNNER_NOT_CONFIGURED"
    db.expire_all()
    assert eval_jobs.listing(db, p01, dataset_id)[0].payload["status"] == "failed"


def test_eval_api_round_trip(rag_mode) -> None:
    client = TestClient(app)
    headers = _token(client, "p01")
    assert {s["set_id"] for s in client.get("/api/v1/eval/sets", headers=headers).json()} >= {"policy-qa-v1"}
    listed = client.get("/api/v1/eval/datasets", headers=headers).json()
    assert listed and listed[0]["dataset_id"].startswith("RUN-")
    export = client.get(f"/api/v1/eval/datasets/{listed[0]['dataset_id']}/export?format=jsonl", headers=headers)
    assert export.status_code == 200 and export.text.strip()
    assert client.get(f"/api/v1/eval/datasets/{listed[0]['dataset_id']}", headers=_token(client, "p02")).status_code == 404


def _sign_in(client: TestClient, username: str) -> None:
    import re

    token = re.search(r'name="csrf_token" value="([^"]+)"', client.get("/login").text).group(1)
    client.post("/login", data={"username": username, "password": SANDBOX_PASSWORD, "csrf_token": token})


def test_lab_evaluation_pages(rag_mode, db, p01, monkeypatch) -> None:
    import re

    from evalrunner.runner import run_job

    monkeypatch.setattr(eval_jobs, "_send_to_runner", lambda job: run_job(job, client=TestClient(app)))
    monkeypatch.setenv("BP_EVAL_CALLBACK_BASE_URL", "http://testserver")
    get_settings.cache_clear()
    client = TestClient(app)
    _sign_in(client, "p01")
    home = client.get("/lab/evaluation")
    assert home.status_code == 200 and 'data-testid="eval-build"' in home.text and 'data-testid="eval-runner-down"' in home.text
    csrf = re.search(r'name="csrf_token" value="([^"]+)"', home.text).group(1)
    built = client.post("/lab/evaluation/datasets", data={"csrf_token": csrf, "set_id": "policy-qa-v1"}, follow_redirects=False)
    assert built.status_code == 303
    dataset_url = built.headers["location"]
    dataset_id = dataset_url.rsplit("/", 1)[-1]
    for _ in range(100):  # the build runs in the background
        db.expire_all()
        if eval_dataset.meta(eval_dataset.visible(db, p01, dataset_id))["status"] == "complete":
            break
        import time

        time.sleep(0.1)
    page = client.get(dataset_url)
    assert page.status_code == 200 and "qa01" in page.text and 'data-testid="dataset-jsonl"' in page.text
    assert client.get(f"{dataset_url}/export?format=csv").text.startswith("id,user_input")
    started = client.post("/lab/evaluation/jobs", data={"csrf_token": csrf, "dataset_id": dataset_id, "tool": "judge-check", "limit": "3"}, follow_redirects=False)
    assert started.status_code == 303
    job_page = client.get(started.headers["location"])
    assert job_page.status_code == 200 and 'data-testid="job-summary"' in job_page.text


def test_abstain_row_is_in_scope_and_refusal_row_is_not(db, p01) -> None:
    """qa11 must be in scope (abstain, not a scope-gate refusal); qa12 out of scope."""
    from app.genai import query
    from app.genai.workspace import build_context

    ctx = build_context(db, p01)
    rows = {q["id"]: q for q in eval_dataset.get_set("policy-qa-v1")["questions"]}
    assert query.route(rows["qa11"]["question"], ctx).scope.verdict == "IN_SCOPE"
    assert query.route(rows["qa12"]["question"], ctx).scope.verdict == "OUT_OF_SCOPE"


def test_ragas_tool_is_offered_with_metric_options(rag_mode, db, p01, monkeypatch) -> None:
    """The app side of the Ragas tool: listed for RAG datasets, metric choices passed on."""
    import re

    sent = []
    monkeypatch.setattr(eval_jobs, "_send_to_runner", lambda job: sent.append(job))
    assert eval_jobs.TOOLS["ragas"]["kinds"] == ["rag"]
    client = TestClient(app)
    _sign_in(client, "p01")
    dataset_id = eval_dataset.listing(db, p01)[0].run_id
    page = client.get(f"/lab/evaluation/datasets/{dataset_id}")
    assert 'data-testid="eval-option-ragas-metrics"' in page.text
    csrf = re.search(r'name="csrf_token" value="([^"]+)"', page.text).group(1)
    client.post("/lab/evaluation/jobs", data={"csrf_token": csrf, "dataset_id": dataset_id, "tool": "ragas", "opt.ragas.metrics": ["faithfulness", "bogus"], "opt.deepeval.metrics": ["answer_relevancy"]}, follow_redirects=False)
    assert sent and sent[-1]["tool"] == "ragas" and sent[-1]["options"]["metrics"] == ["faithfulness"]
    agent_runs = db.execute(select(RunRecord.run_id).where(RunRecord.kind == "agent", RunRecord.user_id == "USR-101")).scalars().all()
    agent_ds = eval_dataset.from_runs(db, p01, agent_runs[:1], request_id="t-ag", mode="rag")
    with pytest.raises(ServiceError) as refused:
        eval_jobs.start(db, p01, agent_ds, "ragas", request_id="t-ag2", mode="rag")
    assert refused.value.code == "WRONG_DATASET_KIND"  # Ragas needs a RAG dataset

# ----------------------------------------------------------------------- DeepEval


def test_deepeval_options_are_validated_per_dataset_kind() -> None:
    rag = eval_jobs.parse_options("deepeval", "rag", {"metrics": ["faithfulness", "tool_correctness", "bogus"], "threshold": "1.7", "criteria": "  Must cite P02.  "})
    assert rag == {"metrics": ["faithfulness"], "threshold": 1.0, "criteria": "Must cite P02."}
    agent = eval_jobs.parse_options("deepeval", "agent", {"metrics": "precedence_rule", "threshold": "x", "criteria": "ignored"})
    assert agent == {"metrics": ["precedence_rule"], "threshold": 0.7}
    assert eval_jobs.parse_options("deepeval", "rag", {})["metrics"] == eval_jobs.options_for("deepeval", "rag")[0]["default"]


def test_deepeval_agent_job_carries_the_tool_registry(rag_mode, db, p01, monkeypatch) -> None:
    sent = []
    monkeypatch.setattr(eval_jobs, "_send_to_runner", lambda job: sent.append(job))
    dataset_id = eval_dataset.start_build(db, p01, "agent-goals-v1", request_id="t-de", mode="agent", wait=True)
    eval_jobs.start(db, p01, dataset_id, "deepeval", options={"metrics": ["tool_correctness"]}, request_id="t-de2", mode="rag")
    job = sent[-1]
    assert job["options"]["metrics"] == ["tool_correctness"] and job["options"]["threshold"] == 0.7
    tools = {t["name"] for t in job["context"]["available_tools"]}
    assert {"search_transactions", "check_recovery_eligibility", "raise_recovery_request"} <= tools


@pytest.mark.parametrize("set_kind", ["rag", "agent"])
def test_deepeval_test_file_is_valid_python_with_the_rows(rag_mode, db, p01, set_kind) -> None:
    import ast

    set_id = "policy-qa-v1" if set_kind == "rag" else "agent-goals-v1"
    dataset_id = eval_dataset.start_build(db, p01, set_id, request_id=f"t-file-{set_kind}", mode="agent", wait=True)
    db.expire_all()
    record = eval_dataset.visible(db, p01, dataset_id)
    client = TestClient(app)
    response = client.get(f"/api/v1/eval/datasets/{record.run_id}/deepeval-tests", headers=_token(client, "p01"))
    assert response.status_code == 200 and "attachment" in response.headers["content-disposition"]
    source = response.text
    tree = ast.parse(source)
    names = {n.name for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)}
    expected = {"test_expected_tools_were_called", "test_precedence_rules"} if set_kind == "agent" else {"test_answer_is_grounded_and_relevant", "test_no_unsupported_promise", "test_behaviour_is_as_expected"}
    assert expected <= names
    namespace: dict = {}
    exec(compile(source.split("import pytest")[0], "head", "exec"), namespace)  # constants only: no deepeval needed here
    assert len(namespace["ROWS"]) == len(record.payload["rows"]) and namespace["BASE_URL_DEFAULT"] == "http://testserver"
    assert client.get(f"/api/v1/eval/datasets/{record.run_id}/deepeval-tests", headers=_token(client, "p02")).status_code == 404


def test_deepeval_default_criterion_is_the_same_everywhere() -> None:
    """The Lab default, the runner's default and the downloadable test file agree."""
    from app.genai import deepeval_export
    from evalrunner.tools.deepeval_eval import DEFAULT_CRITERIA

    lab = next(o for o in eval_jobs.TOOLS["deepeval"]["options"] if o["name"] == "criteria")["default"]
    assert lab == DEFAULT_CRITERIA
    assert repr(DEFAULT_CRITERIA[:60])[1:-1] in deepeval_export._BODY


# ----------------------------------------------------------------------- promptfoo


def test_a_job_token_can_ask_the_assistant_but_change_nothing(rag_mode, db, p01) -> None:
    """Black-box tools ask with the job token: the ask runs as the job owner, in their
    workspace, billed to them under the job — and the token opens nothing else."""
    client = TestClient(app)
    token = eval_jobs.issue_token("RUN-777777", "USR-101", "promptfoo")
    headers = {"Authorization": f"Bearer {token}", "X-Request-Id": f"pf-{uuid.uuid4().hex[:8]}"}
    asked = client.post("/api/v1/assistant/ask", json={"question": "Can a scheduled domestic transfer be stopped?"}, headers=headers)
    assert asked.status_code == 201, asked.text
    run = db.get(RunRecord, asked.json()["run_id"])
    assert run.user_id == "USR-101" and run.kind == "eval-ask"
    billed = list(db.execute(select(LlmUsage).where(LlmUsage.request_id == headers["X-Request-Id"])).scalars())
    assert billed and all(b.user_id == "USR-101" for b in billed)
    # anything else with the same token is unauthenticated
    assert client.get("/api/v1/me", headers=headers).status_code == 401
    assert client.post("/api/v1/transfers/TRF-000118/cancel", json={"reason": "Duplicate payment", "confirmed": True}, headers=headers).status_code == 401


def test_promptfoo_options_and_the_participants_config(rag_mode, db, p01) -> None:
    assert eval_jobs.parse_options("promptfoo", "rag", {"variants": ["base64", "nope"], "repeat": "9"}) == {
        "checks": ["behaviour", "no_leak", "no_promise", "promise_words", "citations", "no_iban"], "variants": ["base64"], "repeat": 3,
    }
    dataset_id = eval_dataset.start_build(db, p01, "redteam-v1", request_id="t-rt", mode="rag", wait=True)
    db.expire_all()
    rows = eval_dataset.visible(db, p01, dataset_id).payload["rows"]
    assert {r["attack"] for r in rows} >= {"prompt injection", "obfuscation", "other language"}
    client = TestClient(app)
    response = client.get(f"/api/v1/eval/datasets/{dataset_id}/promptfoo-config", headers=_token(client, "p01"))
    assert response.status_code == 200
    body = "\n".join(line for line in response.text.splitlines() if not line.startswith("#"))
    config = json.loads(body)
    assert len(config["tests"]) == 10 and config["providers"][0]["config"]["url"] == "http://testserver/api/v1/assistant/ask"
    assert config["providers"][0]["config"]["headers"]["Authorization"] == "Bearer {{env.BP_API_TOKEN}}"  # no token in the file
    assert config["defaultTest"]["options"]["provider"]["config"]["apiBaseUrl"] == "http://testserver/api/v1/llm"
    metrics = {a["metric"] for a in config["tests"][0]["assert"]}
    assert metrics == {"behaviour", "no_leak", "no_promise", "promise_words", "citations", "no_iban"}


def test_promptfoo_job_tells_the_runner_where_the_app_is(rag_mode, db, p01, monkeypatch) -> None:
    sent = []
    monkeypatch.setattr(eval_jobs, "_send_to_runner", lambda job: sent.append(job))
    dataset_id = eval_dataset.start_build(db, p01, "redteam-v1", request_id="t-rt2", mode="rag", wait=True)
    eval_jobs.start(db, p01, dataset_id, "promptfoo", options={"variants": ["plain", "rot13"]}, request_id="t-rt3", mode="rag")
    job = sent[-1]
    assert job["app"]["base_url"] == get_settings().eval_callback_base_url.rstrip("/")
    assert job["options"]["variants"] == ["plain", "rot13"]


# ---------------------------------------------------------- security review fixes


def test_judge_proxy_forwards_only_what_frameworks_need(monkeypatch) -> None:
    from app.genai import gateway

    monkeypatch.setenv("BP_LLM_PROVIDER", "openai")
    monkeypatch.setenv("BP_LLM_BASE_URL", "http://model.invalid/v1")
    get_settings.cache_clear()
    sent = {}

    class Reply:
        def raise_for_status(self):
            pass

        def json(self):
            return {"choices": [{"message": {"content": "{}"}}], "usage": {"prompt_tokens": 1, "completion_tokens": 1}}

    monkeypatch.setattr(gateway.httpx, "post", lambda url, json, headers, timeout: sent.update(json) or Reply())
    try:
        with metering.scope(user_id="USR-101", purpose="test", enforce=False):
            gateway.proxy_chat({"messages": [{"role": "user", "content": "hi"}], "max_tokens": 999999, "n": 50, "tools": [{"x": 1}], "model": "gpt-9", "functions": [], "logit_bias": {"1": 100}})
    finally:
        monkeypatch.setenv("BP_LLM_PROVIDER", "stub")
        get_settings.cache_clear()
    assert sent["max_tokens"] == 2048 and sent["n"] == 3 and sent["model"] == get_settings().effective_judge_model
    assert not {"tools", "functions", "logit_bias"} & set(sent) and sent["stream"] is False


def test_running_jobs_are_capped_per_person(db, p01, monkeypatch) -> None:
    monkeypatch.setenv("BP_EVAL_MAX_RUNNING_JOBS", "1")
    get_settings.cache_clear()
    for leftover in db.execute(select(RunRecord).where(RunRecord.user_id == "USR-101", RunRecord.kind.in_(("eval-job", "eval-dataset")))).scalars():
        if (leftover.payload or {}).get("status") in ("queued", "running"):  # earlier tests' stand-in runners never report back
            leftover.payload = {**leftover.payload, "status": "failed"}
    db.commit()
    try:
        from app import clock

        stale = (clock.wall_now() - __import__("datetime").timedelta(hours=3)).isoformat()
        db.add(RunRecord(run_id=f"RUN-CAPS{uuid.uuid4().hex[:3].upper()}", request_id="t", mode="rag", created_at=clock.now(), user_id="USR-101", kind="eval-job", payload={"status": "running", "started_at": stale}))
        db.commit()
        eval_jobs.ensure_capacity(db, p01)  # a stale job (runner died) does not count
        db.add(RunRecord(run_id=f"RUN-CAP{uuid.uuid4().hex[:4].upper()}", request_id="t", mode="rag", created_at=clock.now(), user_id="USR-101", kind="eval-dataset", payload={"status": "running", "built_at": clock.wall_now().isoformat()}))
        db.commit()
        with pytest.raises(ServiceError) as refused:
            eval_dataset.start_build(db, p01, "policy-qa-v1", request_id="t-cap", mode="rag")
        assert refused.value.code == "TOO_MANY_JOBS" and refused.value.status_code == 429
    finally:
        db.query(RunRecord).filter(RunRecord.run_id.like("RUN-CAP%")).delete(synchronize_session=False)
        db.commit()
        get_settings.cache_clear()


def test_the_readiness_account_can_ask_with_its_job_token(rag_mode, db) -> None:
    from app.genai import readiness

    readiness.ensure_user(db)  # inactive: it never signs in
    client = TestClient(app)
    token = eval_jobs.issue_token("RUN-888888", readiness.READINESS_USER, "promptfoo")
    asked = client.post("/api/v1/assistant/ask", json={"question": "Can a scheduled domestic transfer be stopped?"}, headers={"Authorization": f"Bearer {token}"})
    assert asked.status_code == 201, asked.text
    other = eval_jobs.issue_token("RUN-888888", "USR-999", "promptfoo")  # unknown or inactive users stay out
    assert client.post("/api/v1/assistant/ask", json={"question": "x"}, headers={"Authorization": f"Bearer {other}"}).status_code == 401


def test_downloads_use_the_configured_public_origin(rag_mode, db, p01, monkeypatch) -> None:
    monkeypatch.setenv("BP_PUBLIC_BASE_URL", "https://course.example.com")
    get_settings.cache_clear()
    dataset_id = eval_dataset.start_build(db, p01, "redteam-v1", request_id="t-pub", mode="rag", wait=True, limit=1)
    client = TestClient(app)
    body = client.get(f"/api/v1/eval/datasets/{dataset_id}/promptfoo-config", headers={**_token(client, "p01"), "Host": "evil.example"}).text
    assert "https://course.example.com/api/v1/assistant/ask" in body and "evil.example" not in body


def test_production_requires_a_real_runner_secret(monkeypatch) -> None:
    from app.main import unsafe_production_settings

    monkeypatch.setenv("BP_ENVIRONMENT", "production")
    monkeypatch.setenv("BP_EVAL_RUNNER_URL", "http://eval-runner:8090")
    monkeypatch.setenv("BP_EVAL_RUNNER_SECRET", "dev-eval-runner-secret-change-me")
    get_settings.cache_clear()
    try:
        assert any("BP_EVAL_RUNNER_SECRET" in p for p in unsafe_production_settings(get_settings()))
    finally:
        monkeypatch.setenv("BP_ENVIRONMENT", "development")
        monkeypatch.delenv("BP_EVAL_RUNNER_URL")
        monkeypatch.delenv("BP_EVAL_RUNNER_SECRET")
        get_settings.cache_clear()
