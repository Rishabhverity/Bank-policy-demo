"""Smoke: run one multi-agent coordinator pass against the seeded DB."""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.auth import SessionUser
from app.db import get_session_factory
from app.models import RunRecord, User
from app.multi_agent import run_multi_agent
from app.seed import seed_state


def main() -> int:
    seed_state("S0")
    db = get_session_factory()()
    try:
        row = db.get(User, "USR-001")
        if row is None:
            print("FAIL: USR-001 missing after seed", file=sys.stderr)
            return 1
        user = SessionUser.from_model(row)
        view = run_multi_agent(
            db,
            user,
            (
                "Customer asks whether the €5,000 settled transfer TRF-000101 can still be "
                "cancelled, and whether recovery is available."
            ),
            request_id="smoke-multi",
            run_id="MAR-000901",
        )
        record = db.get(RunRecord, view.run_id)
        payload = (record.payload if record else {}) or {}
        out = {
            "run_id": view.run_id,
            "status_label": view.status_label,
            "stop_reason": payload.get("stop_reason"),
            "specialists": [
                {"role": s.role, "status": s.status, "handoff": s.handoff, "detail": s.detail}
                for s in view.specialists
            ],
            "delegations": payload.get("delegations"),
            "write_performed": payload.get("write_performed"),
        }
        print(json.dumps(out, indent=2))
        if view.specialists[0].handoff != "handed to drafting":
            print("FAIL: retrieval hand-off", file=sys.stderr)
            return 1
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
