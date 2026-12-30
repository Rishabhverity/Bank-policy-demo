"""Smoke Step 1: start recovery agent run and approve the first write."""

from __future__ import annotations

import json
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.seed import SANDBOX_PASSWORD, seed_state

BASE = "http://127.0.0.1:8080"


def req(method: str, path: str, data: dict | None = None, token: str | None = None):
    body = None if data is None else json.dumps(data).encode()
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(
        f"{BASE}{path}", data=body, headers=headers, method=method
    )
    with urllib.request.urlopen(request, timeout=120) as resp:
        return resp.status, json.loads(resp.read().decode())


def main() -> None:
    seed_state("S0")
    _, ver = req("GET", "/version")
    mode = ver.get("mode") or ver
    print("mode", mode)
    assert mode == "agent", mode

    _, tok = req(
        "POST",
        "/api/v1/auth/token",
        {"username": "asha", "password": SANDBOX_PASSWORD},
    )
    token = tok["access_token"]

    _, run = req(
        "POST",
        "/api/v1/assistant/agent/runs",
        {"goal": "Please raise recovery for settled transfer TRF-000060 for the customer"},
        token,
    )
    print(
        "start",
        run["run_id"],
        run["status"],
        "approve_step=",
        run.get("approve_step"),
        "stop=",
        run.get("stop_reason"),
    )
    assert run["status"] == "awaiting_approval"
    assert run.get("approve_step") == 4
    assert run.get("plan_artifact")

    _, appr = req(
        "POST",
        f"/api/v1/assistant/agent/runs/{run['run_id']}/approve",
        {},
        token,
    )
    step4 = next(s for s in appr["steps"] if s["step"] == 4)
    print("approve", appr["status"], "step4=", step4["tool"], step4["status"])
    assert step4["status"] == "ok"
    print("OK agent recovery smoke")


if __name__ == "__main__":
    main()
