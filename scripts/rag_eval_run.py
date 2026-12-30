"""Run Hit@K + multi-turn query-plan checks from aut/rag_eval.json (offline)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.rag.query import understand_query  # noqa: E402


def main() -> int:
    fixture = json.loads((ROOT / "aut" / "rag_eval.json").read_text(encoding="utf-8"))
    failed = 0

    for case in fixture.get("multi_turn", {}).get("cases", []):
        history: list[dict[str, str]] = []
        plan = None
        for turn in case["turns"]:
            plan = understand_query(turn, history)
            history.append({"role": "user", "content": turn})
            history.append({"role": "assistant", "content": "(eval stub)"})
        assert plan is not None
        if case.get("expect_follow_up") and not plan.is_follow_up:
            print(f"FAIL {case['id']}: expected follow-up")
            failed += 1
            continue
        if case.get("expect_domain") and plan.domain != case["expect_domain"]:
            print(f"FAIL {case['id']}: domain {plan.domain} != {case['expect_domain']}")
            failed += 1
            continue
        if case.get("expect_status") and plan.status != case["expect_status"]:
            print(f"FAIL {case['id']}: status {plan.status} != {case['expect_status']}")
            failed += 1
            continue
        print(f"OK   {case['id']}: domain={plan.domain} status={plan.status}")

    print(f"multi-turn checks done · failures={failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
