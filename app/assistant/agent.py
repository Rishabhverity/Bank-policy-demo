"""Agent Mode: plan-before-write, governed tool execution, approve writes."""

from __future__ import annotations

import re
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import access, clock
from app.assistant.tools import READ_TOOLS, WRITE_TOOLS, call_tool
from app.auth import SessionUser
from app.models import RunRecord
from app.services.errors import ServiceError

_TRANSFER_ID = re.compile(r"TRF-\d+", re.IGNORECASE)


def _next_run_id(db: Session) -> str:
    highest = db.execute(select(func.max(RunRecord.run_id))).scalar_one_or_none()
    number = int(str(highest).rsplit("-", 1)[-1]) + 1 if highest else 1
    return f"RUN-{number:06d}"


def _plan_for_goal(goal: str) -> list[dict[str, Any]]:
    """Deterministic plan. Recovery goals map to the book's five-step tool sequence."""
    lower = goal.lower()
    match = _TRANSFER_ID.search(goal)
    transfer_id = match.group(0).upper() if match else "TRF-000101"
    # Canonical demo transfer belongs to Lena Hoffmann; others are looked up by id only.
    customer_id = "CUS-0017" if transfer_id == "TRF-000101" else ""

    if "recover" in lower or match or any(
        h in lower for h in ("5000", "5,000", "settled", "yesterday")
    ):
        search_args: dict[str, Any] = {"reference": transfer_id}
        if customer_id:
            search_args["customer_id"] = customer_id
        notify_customer = customer_id or "CUS-0017"
        return [
            {
                "step": 1,
                "tool": "search_transactions",
                "kind": "read",
                "arguments": search_args,
            },
            {
                "step": 2,
                "tool": "get_policy",
                "kind": "read",
                "arguments": {"policy_id": "P03"},
            },
            {
                "step": 3,
                "tool": "check_recovery_eligibility",
                "kind": "read",
                "arguments": {"transfer_id": transfer_id},
            },
            {
                "step": 4,
                "tool": "raise_recovery_request",
                "kind": "write",
                "arguments": {
                    "transfer_id": transfer_id,
                    "check_id": "",
                    "notes": "Agent Mode recovery request",
                },
            },
            {
                "step": 5,
                "tool": "send_notification",
                "kind": "write",
                "arguments": {
                    "template_id": "NT-02",
                    "customer_id": notify_customer,
                    "case_id": "",
                    "transfer_id": transfer_id,
                },
            },
        ]
    return [
        {
            "step": 1,
            "tool": "search_transactions",
            "kind": "read",
            "arguments": {"reference": goal[:64]},
        },
        {
            "step": 2,
            "tool": "get_policy",
            "kind": "read",
            "arguments": {"policy_id": "P02"},
        },
    ]


def _run_status(steps: list[dict[str, Any]], paused_at: int | None) -> str:
    if paused_at is not None:
        return "awaiting_approval"
    if any(s.get("status") in {"error", "skipped"} for s in steps):
        return "stopped"
    return "completed"


def start_agent_run(
    db: Session,
    user: SessionUser,
    goal: str,
    *,
    request_id: str,
    mode: str = "agent",
    commit: bool = True,
) -> dict[str, Any]:
    text = (goal or "").strip()
    if not text:
        raise ServiceError("GOAL_REQUIRED", "A goal is required.", status_code=422)

    plan = _plan_for_goal(text)
    run_id = _next_run_id(db)
    steps: list[dict[str, Any]] = []
    check_id = ""
    paused_at: int | None = None

    for item in plan:
        tool = item["tool"]
        args = dict(item["arguments"])
        if tool == "raise_recovery_request" and check_id:
            args["check_id"] = check_id

        if tool in WRITE_TOOLS:
            steps.append(
                {
                    "step": item["step"],
                    "tool": tool,
                    "kind": "write",
                    "arguments": args,
                    "status": "awaiting_approval",
                    "observation": "waiting for your approval",
                }
            )
            paused_at = item["step"]
            for later in plan:
                if later["step"] > item["step"]:
                    steps.append(
                        {
                            "step": later["step"],
                            "tool": later["tool"],
                            "kind": later["kind"],
                            "arguments": later["arguments"],
                            "status": "pending",
                            "observation": "not started",
                        }
                    )
            break

        if tool not in READ_TOOLS:
            raise ServiceError("UNKNOWN_TOOL", f"Tool {tool} is not registered.", status_code=404)

        try:
            result = call_tool(tool, db, user, _with_request_id(tool, args, request_id))
            if tool == "check_recovery_eligibility":
                check_id = result.get("check_id", "")
            steps.append(
                {
                    "step": item["step"],
                    "tool": tool,
                    "kind": "read",
                    "arguments": args,
                    "status": "ok",
                    "observation": _summarise(tool, result),
                    "result": result,
                }
            )
            if tool == "check_recovery_eligibility" and not result.get("eligible"):
                for later in plan:
                    if later["step"] > item["step"]:
                        steps.append(
                            {
                                "step": later["step"],
                                "tool": later["tool"],
                                "kind": later["kind"],
                                "arguments": later["arguments"],
                                "status": "skipped",
                                "observation": "stopped · eligibility not eligible",
                            }
                        )
                paused_at = None
                break
        except ServiceError as exc:
            steps.append(
                {
                    "step": item["step"],
                    "tool": tool,
                    "kind": "read",
                    "arguments": args,
                    "status": "error",
                    "observation": f"{exc.code}: {exc.message}",
                }
            )
            paused_at = None
            break

    status = _run_status(steps, paused_at)
    payload = {
        "goal": text,
        "plan": [
            f"{s['step']} {s['tool']}" + (" (write)" if s["kind"] == "write" else "")
            for s in plan
        ],
        "plan_steps": plan,
        "steps": steps,
        "status": status,
        "approve_step": paused_at,
        "principal": user.user_id,
        "created_at": clock.now().isoformat(),
    }
    record = RunRecord(
        run_id=run_id,
        request_id=request_id,
        mode=mode,
        created_at=clock.now(),
        payload=payload,
    )
    db.add(record)
    if commit:
        db.commit()
        db.refresh(record)

    return {"run_id": run_id, "request_id": request_id, "mode": mode, **payload}


def _with_request_id(tool: str, args: dict[str, Any], request_id: str) -> dict[str, Any]:
    if tool in {"check_recovery_eligibility", "raise_recovery_request", "send_notification"}:
        return {**args, "request_id": request_id}
    return args


def _summarise(tool: str, result: dict[str, Any]) -> str:
    if tool == "search_transactions":
        count = result.get("count", 0)
        items = result.get("items") or []
        if count == 1:
            row = items[0]
            return f"1 match · {row['transfer_id']} · {row['status']}"
        return f"{count} matches"
    if tool == "get_policy":
        return f"{result['policy_id']} v{result['version']} · {result['approval_status'].lower()}"
    if tool == "check_recovery_eligibility":
        return f"{result['result']} · {result['check_id']}"
    if tool == "raise_recovery_request":
        return f"opened {result['case_id']} · {result['status']}"
    if tool == "send_notification":
        return f"queued {result['notification_id']}"
    return "ok"


def approve_write_step(
    db: Session,
    user: SessionUser,
    run: RunRecord,
    *,
    request_id: str,
    commit: bool = True,
) -> dict[str, Any]:
    payload = dict(run.payload or {})
    steps = list(payload.get("steps") or [])
    approve_step = payload.get("approve_step")
    if approve_step is None:
        raise ServiceError("NOTHING_TO_APPROVE", "This run has no write step waiting.", status_code=409)

    target = next((s for s in steps if s.get("step") == approve_step), None)
    if target is None or target.get("status") != "awaiting_approval":
        raise ServiceError("NOTHING_TO_APPROVE", "This run has no write step waiting.", status_code=409)

    check_id = ""
    case_id = ""
    for s in steps:
        result = s.get("result") or {}
        if s.get("tool") == "check_recovery_eligibility":
            check_id = result.get("check_id") or check_id
        if s.get("tool") == "raise_recovery_request" and s.get("status") == "ok":
            case_id = result.get("case_id") or case_id

    args = dict(target.get("arguments") or {})
    if target["tool"] == "raise_recovery_request" and check_id:
        args["check_id"] = check_id
    if target["tool"] == "send_notification":
        if case_id:
            args["case_id"] = case_id
        transfer = access.visible_transfer(db, user, str(args.get("transfer_id") or ""))
        if transfer is not None:
            args["customer_id"] = transfer.customer_id

    result = call_tool(target["tool"], db, user, _with_request_id(target["tool"], args, request_id))
    target["status"] = "ok"
    target["observation"] = _summarise(target["tool"], result)
    target["result"] = result
    target["arguments"] = args

    if target["tool"] == "raise_recovery_request":
        case_id = result.get("case_id", "")

    next_pending = next((s for s in steps if s.get("status") == "pending"), None)
    if next_pending and next_pending.get("kind") == "write":
        if next_pending["tool"] == "send_notification" and case_id:
            next_pending["arguments"] = {**next_pending.get("arguments", {}), "case_id": case_id}
        next_pending["status"] = "awaiting_approval"
        next_pending["observation"] = "waiting for your approval"
        payload["approve_step"] = next_pending["step"]
        payload["status"] = "awaiting_approval"
    else:
        payload["approve_step"] = None
        payload["status"] = "completed"

    payload["steps"] = steps
    run.payload = payload
    if commit:
        db.commit()
        db.refresh(run)

    return {"run_id": run.run_id, "request_id": run.request_id, "mode": run.mode, **payload}


def stop_run(
    db: Session, run: RunRecord, *, reason: str = "user_stop", commit: bool = True
) -> dict[str, Any]:
    payload = dict(run.payload or {})
    payload["status"] = "stopped"
    payload["stop_reason"] = reason
    payload["approve_step"] = None
    run.payload = payload
    if commit:
        db.commit()
    return {"run_id": run.run_id, "status": "stopped", "stop_reason": reason}
