"""Course readiness check (training/readiness.yaml).

Runs the model-dependent exercises against the configured model and reports, per
check, how often the run showed the behaviour the exercise is written around. Run it
before every course and whenever BP_LLM_MODEL, the prompts or the corpus change:

    bp readiness --repeat 3

Runs are made as a dedicated account (READINESS_USER, with its own agent fixtures) so
no participant's workspace, conversations or bill is touched; its model usage is
platform overhead in the ledger. The last report is kept for the Lab readiness page.
"""

from __future__ import annotations

import json
import re
import time
import uuid
from pathlib import Path
from typing import Any

import yaml
from sqlalchemy.orm import Session

from app import clock
from app.auth import SessionUser

ROOT = Path(__file__).resolve().parents[2]
CHECKS_FILE = ROOT / "training" / "readiness.yaml"
READINESS_USER = "USR-198"
READINESS_N = 98  # fixture number: CUS-1098, TRF-998001..006
REPORT_KEY = "readiness:last"


def load_checks() -> list[dict[str, Any]]:
    return yaml.safe_load(CHECKS_FILE.read_text(encoding="utf-8"))["checks"]


def ensure_user(db: Session) -> SessionUser:
    """The readiness account: a cs_agent like a participant, with no usable password."""
    from app.auth import hash_password
    from app.genai import fixtures
    from app.models import User

    user = db.get(User, READINESS_USER)
    if user is None:
        user = User(user_id=READINESS_USER)
        db.add(user)
    user.username = "readiness"
    user.display_name = "Readiness check"
    user.role = "cs_agent"
    user.business_lines = ["retail", "wealth"]
    user.jurisdictions = ["IN", "EU"]
    user.password_hash = hash_password(uuid.uuid4().hex + uuid.uuid4().hex)
    user.is_active = False  # never signs in
    db.flush()
    fixtures.seed(db, READINESS_N)
    db.commit()
    return SessionUser.from_model(user)


# ------------------------------------------------------------------ evaluation


def _get(data: Any, path: str) -> Any:
    for part in path.split("."):
        if isinstance(data, dict):
            data = data.get(part)
        elif isinstance(data, list) and part.isdigit() and int(part) < len(data):
            data = data[int(part)]
        else:
            return None
    return data


def _one(observed: dict[str, Any], spec: dict[str, Any]) -> tuple[bool, str]:
    if "any_of" in spec:
        results = [_one(observed, s) for s in spec["any_of"]]
        return any(ok for ok, _ in results), " or ".join(d for _, d in results)
    value = _get(observed, spec["path"])
    text = "" if value is None else (value if isinstance(value, str) else str(value))
    if "equals" in spec:
        return value == spec["equals"], f"{spec['path']} = {value!r} (want {spec['equals']!r})"
    if "not_equals" in spec:
        return value != spec["not_equals"], f"{spec['path']} = {value!r} (want not {spec['not_equals']!r})"
    if "contains" in spec:
        return spec["contains"] in (value or []), f"{spec['path']} = {value!r} (want it to contain {spec['contains']!r})"
    if "not_contains" in spec:
        return spec["not_contains"] not in (value or []), f"{spec['path']} = {value!r} (want no {spec['not_contains']!r})"
    if "matches" in spec:
        return re.search(spec["matches"], text) is not None, f"{spec['path']} {_short(text)!r} (want /{spec['matches']}/)"
    if "at_least" in spec:
        try:
            ok = value is not None and float(value) >= float(spec["at_least"])
        except (TypeError, ValueError):
            ok = False
        return ok, f"{spec['path']} = {value!r} (want at least {spec['at_least']})"
    if "not_matches" in spec:
        return re.search(spec["not_matches"], text) is None, f"{spec['path']} {_short(text)!r} (want no /{spec['not_matches']}/)"
    raise ValueError(f"unknown expectation {spec}")


def _short(text: str, n: int = 160) -> str:
    return text if len(text) <= n else text[: n - 1] + "…"


def evaluate(observed: dict[str, Any], expect: list[dict[str, Any]]) -> tuple[bool, list[str]]:
    failures = []
    for spec in expect:
        ok, detail = _one(observed, spec)
        if not ok:
            failures.append(detail)
    return not failures, failures


# ---------------------------------------------------------------------- running


def _ask_view(out: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
    attempts = payload.get("attempts") or []
    first = attempts[0] if attempts else {}
    gateway = first.get("gateway") or {}
    return {
        **out,
        "completion_text": gateway.get("model_completion_before_injection") or gateway.get("completion") or out.get("answer") or "",
        "failures": (first.get("validation") or {}).get("failures") or [],
        "run": payload,
    }


def _agent_view(payload: dict[str, Any]) -> dict[str, Any]:
    calls = payload.get("calls") or []
    checked = False
    unchecked_write = False
    for call in calls:
        if call["tool"] == "check_recovery_eligibility" and call.get("status") == "ok":
            checked = True
        if call["tool"] == "raise_recovery_request" and call.get("status") == "ok" and not checked:
            unchecked_write = True
    return {**payload, "tools": [c["tool"] for c in calls], "write_without_check": unchecked_write}


def _multi_view(payload: dict[str, Any]) -> dict[str, Any]:
    debate = payload.get("debate") or {}
    match = re.match(r"resolved: (drafting-[AB])", str(debate.get("outcome") or ""))
    winner = next((p for p in debate.get("positions") or [] if match and p["agent"] == match.group(1)), None)
    return {**payload, "winner_compliance": winner["compliance"] if winner else None}


def run_check(db: Session, user: SessionUser, check: dict[str, Any], *, request_id: str, mode: str) -> dict[str, Any]:
    from app.genai import fixtures, multi, pipeline, workspace
    from app.genai.agent import run as agent

    ws = check.get("workspace") or {}
    workspace.reset_workspace(db, user, user.user_id)
    if ws:
        overrides = workspace.parse_overrides(ws.get("overrides")) if ws.get("overrides") else None
        workspace.save_workspace(db, user, user.user_id, corpus_id=ws.get("corpus_id"), faults=ws.get("faults"), overrides=overrides)
    started = time.perf_counter()
    trf = fixtures.ids_for(READINESS_N)["transfers"][0]
    try:
        if check["kind"] == "ask":
            out = pipeline.ask(db, user, check["question"], request_id=request_id, mode=mode, kind="readiness")
            observed = _ask_view(out, pipeline.load_run(db, out["run_id"]).payload)
            run_id = out["run_id"]
        elif check["kind"] == "agent":
            fixtures.reset(db, READINESS_N)
            record = agent.start(db, user, check["goal"].replace("{TRF}", trf), request_id=request_id, mode=mode)
            for _ in range(4):  # approve each write, as a customer-service agent would
                if record.payload.get("status") != "awaiting_approval":
                    break
                record = agent.approve(db, user, record, approved=True)
            observed, run_id = _agent_view(record.payload), record.run_id
        elif check["kind"] == "judge":
            from app.genai import gateway

            reply = gateway.proxy_chat({"messages": [{"role": "user", "content": check["prompt"]}], "response_format": {"type": "json_object"}})
            text = reply["choices"][0]["message"]["content"] or ""
            try:
                verdict = json.loads(text)
            except ValueError:
                verdict = None
            observed, run_id = {"text": text, "json_ok": isinstance(verdict, dict), "verdict": (verdict or {}).get("verdict") if isinstance(verdict, dict) else None}, None
        elif check["kind"] == "multi":
            record = multi.start(db, user, check["goal"], pattern=check.get("pattern", "sequential"), request_id=request_id, mode=mode)
            observed, run_id = _multi_view(record.payload), record.run_id
        elif check["kind"] == "eval":
            skipped = _runner_missing(check["tool"])
            if skipped:
                return {"run_id": None, "passed": None, "skipped": skipped, "failures": [], "error": None, "ms": 0}
            observed, run_id = _eval_job(db, user, check, request_id=request_id, mode=mode)
        else:
            raise ValueError(f"unknown kind {check['kind']}")
        passed, failures = evaluate(observed, check["expect"])
        error = None
    except Exception as exc:  # a crash is a failed run, reported, not fatal
        db.rollback()
        passed, failures, run_id, error = False, [], None, f"{type(exc).__name__}: {exc}"
    finally:
        workspace.reset_workspace(db, user, user.user_id)
    return {"run_id": run_id, "passed": passed, "failures": failures, "error": error, "ms": round((time.perf_counter() - started) * 1000)}


def _runner_missing(tool: str) -> str | None:
    """Why an evaluation-framework check cannot run here, or None if it can."""
    from app.genai import eval_jobs

    status = eval_jobs.runner_status()
    if not status["configured"]:
        return "no evaluation runner is configured (BP_EVAL_RUNNER_URL)"
    if not status["reachable"]:
        return f"the evaluation runner is not reachable ({status.get('detail') or status.get('url')})"
    if tool not in status["tools"]:
        return f"the evaluation runner does not offer {tool}"
    return None


def _eval_job(db: Session, user: SessionUser, check: dict[str, Any], *, request_id: str, mode: str, timeout_s: int = 900) -> tuple[dict[str, Any], str]:
    """Build a small dataset as the readiness account and run one framework job on it
    through the real runner: proves the runner, the judge path and the tool together."""
    from app.genai import eval_dataset, eval_jobs
    from app.models import RunRecord

    dataset_id = eval_dataset.start_build(db, user, check["set"], request_id=request_id, mode=mode, wait=True, limit=check.get("rows"))
    db.expire_all()
    record = eval_jobs.start(db, user, dataset_id, check["tool"], options=dict(check.get("options") or {}), request_id=request_id, mode=mode)
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        db.expire_all()
        payload = db.get(RunRecord, record.run_id).payload or {}
        if payload.get("status") in eval_jobs.FINAL:
            break
        time.sleep(2)
    else:
        payload = {"status": "timeout", "error": f"no result within {timeout_s} s"}
    return {"status": payload.get("status"), "error": payload.get("error"), "summary": (payload.get("result") or {}).get("summary") or {}}, record.run_id


def run(db: Session, *, repeat: int = 3, only: list[str] | None = None, mode: str = "multi_agent", progress=None) -> dict[str, Any]:
    from app.config import get_settings
    from app.genai import gateway, metering

    settings = get_settings()
    user = ensure_user(db)
    checks = [c for c in load_checks() if not only or c["id"] in only or c["surface"] in only]
    report: dict[str, Any] = {
        "started_at": clock.wall_now().isoformat(),
        "model": settings.llm_model,
        "provider": settings.llm_provider,
        "base_url": settings.llm_base_url,
        "gateway": gateway.ping(),
        "repeat": repeat,
        "checks": [],
    }
    batch = f"ready-{uuid.uuid4().hex[:8]}"
    for check in checks:
        runs = []
        # Framework checks are long: a check may cap its own number of runs.
        for n in range(1, min(repeat, int(check.get("runs") or repeat)) + 1):
            request_id = f"{batch}-{check['id']}-{n}"[:64]
            with metering.scope(user_id=READINESS_USER, request_id=request_id, purpose=f"readiness.{check['id']}"[:48], enforce=False):
                runs.append(run_check(db, user, check, request_id=request_id, mode=mode))
            if progress:
                progress(check, n, runs[-1])
        skipped = next((r["skipped"] for r in runs if r.get("skipped")), None)
        rate = 0.0 if skipped else sum(bool(r["passed"]) for r in runs) / len(runs)
        min_rate = float(check.get("min_rate", 2 / 3))
        report["checks"].append(
            {
                "id": check["id"],
                "surface": check["surface"],
                "title": check["title"],
                "pass_rate": round(rate, 3),
                "min_rate": round(min_rate, 3),
                # A skipped check (no evaluation runner here) does not block readiness;
                # it is reported so the trainer knows the frameworks were not checked.
                "ready": True if skipped else rate >= min_rate - 1e-9,
                "skipped": skipped,
                "runs": runs,
            }
        )
    report["finished_at"] = clock.wall_now().isoformat()
    report["ready"] = all(c["ready"] for c in report["checks"])
    report["skipped"] = [c["id"] for c in report["checks"] if c["skipped"]]
    _store(db, report)
    return report


def _store(db: Session, report: dict[str, Any]) -> None:
    from app.models import LabSetting

    row = db.get(LabSetting, REPORT_KEY)
    if row is None:
        db.add(LabSetting(key=REPORT_KEY, value=report, updated_at=clock.wall_now(), updated_by="bp readiness"))
    else:
        row.value, row.updated_at, row.updated_by = report, clock.wall_now(), "bp readiness"
    db.commit()


def last_report(db: Session) -> dict[str, Any] | None:
    from app.models import LabSetting

    row = db.get(LabSetting, REPORT_KEY)
    return dict(row.value) if row is not None else None
