"""HTTP front of the evaluation runner: GET /health, POST /jobs (runs in the background).

POST /jobs is refused unless it carries the shared secret (header X-Eval-Secret, env
BP_EVAL_RUNNER_SECRET) and every URL in the job — judge, callback, app — starts with
the configured app origin (env BP_EVAL_APP_URL). Without these a forged job could make
the runner call arbitrary URLs with arbitrary tokens (security review H3). Both checks
apply when their variable is set; docker-compose sets them.
"""

from __future__ import annotations

import hmac
import os
import threading
from typing import Any

from fastapi import FastAPI, Header
from fastapi.responses import JSONResponse

from evalrunner.runner import run_job, versions
from evalrunner.tools import TOOLS

app = FastAPI(title="BankPolicy evaluation runner", docs_url=None, redoc_url=None)


@app.get("/health")
def health() -> dict[str, Any]:
    return {"status": "ok", "tools": sorted(TOOLS), "versions": versions()}


def _job_urls(job: dict[str, Any]) -> list[str]:
    return [u for u in ((job.get("judge") or {}).get("base_url"), (job.get("callback") or {}).get("url"), (job.get("app") or {}).get("base_url")) if u]


def refusal(job: dict[str, Any], secret_header: str | None) -> str | None:
    secret = os.environ.get("BP_EVAL_RUNNER_SECRET", "")
    if secret and not hmac.compare_digest(secret, secret_header or ""):
        return "missing or wrong shared secret (X-Eval-Secret header)"
    origin = os.environ.get("BP_EVAL_APP_URL", "").rstrip("/")
    if origin and any(not (u == origin or u.startswith(origin + "/")) for u in _job_urls(job)):
        return f"job URLs must point at {origin}"
    if job.get("tool") not in TOOLS:
        return f"unknown tool {job.get('tool')!r}"
    return None


@app.post("/jobs", status_code=202)
def submit(job: dict[str, Any], x_eval_secret: str | None = Header(default=None)):
    reason = refusal(job, x_eval_secret)
    if reason:
        return JSONResponse({"accepted": False, "error": reason}, status_code=403 if "secret" in reason or "URLs" in reason else 422)
    threading.Thread(target=run_job, args=(job,), daemon=True).start()
    return {"accepted": True, "job_id": job.get("job_id")}
