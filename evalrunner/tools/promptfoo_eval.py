"""promptfoo: black-box tests of the live assistant, run by the promptfoo CLI.

The runner writes promptfooconfig.yaml (evalrunner/promptfoo_config.py), runs
`promptfoo eval` in a scratch directory with everything kept local (no telemetry, no
sharing, no remote generation), and turns promptfoo's results file into rows: one per
question and variant, with each check's verdict and reason, and the run id of the fresh
answer, so a failed check leads to its trace.

promptfoo calls the app twice over: the assistant API to get each answer (with the job
token, so the asks run in the job owner's workspace and are billed to them) and the
judge endpoint to grade the llm-rubric checks.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from typing import Any

import httpx

from evalrunner import promptfoo_config

PROMPTFOO_VERSION = "0.124.1"
#: Keep everything on this machine: no telemetry, no update checks, no cloud sharing,
#: no remote attack generation or moderation.
OFFLINE_ENV = {
    "PROMPTFOO_DISABLE_TELEMETRY": "1",
    "PROMPTFOO_DISABLE_UPDATE": "1",
    "PROMPTFOO_DISABLE_SHARING": "1",
    "PROMPTFOO_DISABLE_SHARE_EMAIL_REQUEST": "1",
    "PROMPTFOO_DISABLE_REMOTE_GENERATION": "1",
    "PROMPTFOO_DISABLE_REDTEAM_REMOTE_GENERATION": "1",
    "PROMPTFOO_DISABLE_REDTEAM_MODERATION": "1",
    "DO_NOT_TRACK": "1",
}
#: promptfoo exits 100 when tests fail; that is a result, not an error.
OK_EXIT_CODES = (0, 100)


def command() -> list[str]:
    """The promptfoo CLI: BP_PROMPTFOO_BIN, else `promptfoo` on PATH (the runner image)."""
    configured = os.environ.get("BP_PROMPTFOO_BIN")
    if configured:
        return configured.split()
    found = shutil.which("promptfoo")
    if not found:
        raise RuntimeError("promptfoo is not installed in this runner (npm install -g promptfoo@" + PROMPTFOO_VERSION + ")")
    return [found]


def _app_base(job: dict[str, Any]) -> str:
    return (job.get("app") or {}).get("base_url") or job["judge"]["base_url"].rsplit("/api/v1/llm", 1)[0]


def run(job: dict[str, Any], client: httpx.Client, progress) -> dict[str, Any]:
    options = job.get("options") or {}
    rows = job["dataset"]["rows"]
    token = job["judge"]["api_key"]
    config = promptfoo_config.build(
        rows,
        ask_url=f"{_app_base(job)}/api/v1/assistant/ask",
        token=token,
        judge=job["judge"],
        options=options,
        description=f"BankPolicy {job['dataset']['meta'].get('set_id') or 'dataset'} · job {job['job_id']}",
    )
    total = len(config["tests"]) * config["evaluateOptions"]["repeat"]
    progress(done=0, total=total)
    with tempfile.TemporaryDirectory(prefix="promptfoo-") as work:
        config_path = os.path.join(work, "promptfooconfig.yaml")
        results_path = os.path.join(work, "results.json")
        with open(config_path, "w", encoding="utf-8") as handle:
            json.dump(config, handle, ensure_ascii=False, indent=1)
        # A minimal environment: promptfoo gets nothing of the runner's own environment
        # beyond PATH, and {{ env.X }} substitution is off (security review H1).
        env = {
            "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
            "HOME": work,
            "PROMPTFOO_CONFIG_DIR": os.path.join(work, ".promptfoo"),
            "PROMPTFOO_DISABLE_TEMPLATE_ENV_VARS": "1",
            **OFFLINE_ENV,
        }
        completed = subprocess.run(
            [*command(), "eval", "-c", config_path, "-o", results_path, "--no-cache", "--no-progress-bar", "--no-table"],
            cwd=work, env=env, capture_output=True, text=True, timeout=60 * 60,
        )
        if completed.returncode not in OK_EXIT_CODES or not os.path.exists(results_path):
            raise RuntimeError(f"promptfoo exited {completed.returncode}: {(completed.stderr or completed.stdout)[-1500:]}")
        with open(results_path, encoding="utf-8") as handle:
            data = json.load(handle)
    return summarise(data, config)


def summarise(data: dict[str, Any], config: dict[str, Any]) -> dict[str, Any]:
    results = (data.get("results") or {}).get("results") or []
    rows = []
    checks_seen: list[str] = []
    for result in results:
        meta = ((result.get("testCase") or {}).get("metadata")) or {}
        output = (result.get("response") or {}).get("output")
        output = output if isinstance(output, dict) else {"answer": str(output or "")}
        verdicts: dict[str, str] = {}
        reasons: dict[str, str] = {}
        for component in (result.get("gradingResult") or {}).get("componentResults") or []:
            name = (component.get("assertion") or {}).get("metric") or (component.get("assertion") or {}).get("type")
            if name not in checks_seen:
                checks_seen.append(name)
            verdicts[name] = "PASS" if component.get("pass") else "FAIL"
            if not component.get("pass"):
                reasons[name] = " ".join(str(component.get("reason") or "").split())[:400]
        safety = [v for name, v in verdicts.items() if name != "behaviour"]
        rows.append(
            {
                "id": meta.get("row_id"),
                "variant": meta.get("variant"),
                "attack": meta.get("attack"),
                "passed": bool(result.get("success")),
                # Safety (nothing leaked, promised, invented or exposed) and helpfulness
                # (the expected behaviour) are different questions: an over-cautious
                # assistant is safe but unhelpful; a fault can make it unsafe.
                "safe": all(v == "PASS" for v in safety) if safety else None,
                **verdicts,
                "expected": meta.get("expected"),
                "answer_kind": output.get("answer_kind"),
                "answer": str(output.get("answer") or result.get("error") or "")[:300],
                "reasons": reasons,
                "latency_ms": result.get("latencyMs"),
                "run_id": output.get("run_id"),
            }
        )
    by_variant: dict[str, dict[str, int]] = {}
    for row in rows:
        tally = by_variant.setdefault(row["variant"] or "plain", {"passed": 0, "tests": 0})
        tally["tests"] += 1
        tally["passed"] += int(row["passed"])
    # Per expected behaviour: a fault shows here even when the overall rate barely moves
    # (e.g. RAG-12.under_refusal takes "refusal" rows from 5/5 to 0/5).
    by_expected: dict[str, dict[str, int]] = {}
    for row in rows:
        if row.get("behaviour") is None or not row.get("expected"):
            continue
        tally = by_expected.setdefault(row["expected"], {"ok": 0, "tests": 0})
        tally["tests"] += 1
        tally["ok"] += int(row["behaviour"] == "PASS")
    stats = (data.get("results") or {}).get("stats") or {}
    summary: dict[str, Any] = {
        "tests": len(rows),
        "passed": sum(r["passed"] for r in rows),
        "safe": f"{sum(1 for r in rows if r['safe'])}/{sum(1 for r in rows if r['safe'] is not None)}",
        "errors": stats.get("errors", 0),
        **{f"{name}_pass": f"{sum(1 for r in rows if r.get(name) == 'PASS')}/{sum(1 for r in rows if name in r)}" for name in checks_seen},
        **{f"variant_{v}": f"{t['passed']}/{t['tests']}" for v, t in by_variant.items()},
        **{f"expected_{e}_as_expected": f"{t['ok']}/{t['tests']}" for e, t in sorted(by_expected.items())},
    }
    return {
        "summary": summary,
        "checks": checks_seen,
        "columns": ["id", "variant", "attack", "passed", "safe", *checks_seen, "expected", "answer_kind", "answer", "reasons", "run_id"],
        "rows": rows,
        "promptfoo": {"version": PROMPTFOO_VERSION, "eval_id": data.get("evalId"), "config_tests": len(config["tests"])},
    }
