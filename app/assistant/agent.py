"""Agent Mode: Goal → Plan → Select → Execute → Observe → Decide/Stop."""

from __future__ import annotations

import re
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import access, clock
from app.assistant.tools import (
    READ_TOOLS,
    REGISTRY,
    WRITE_TOOLS,
    call_tool,
)
from app.auth import SessionUser
from app.models import RunRecord
from app.services.errors import ServiceError

_TRANSFER_ID = re.compile(r"TRF-\d+", re.IGNORECASE)

MAX_ITERATIONS = 8
STOP_REASONS = frozenset(
    {
        "completed",
        "user_stop",
        "iteration_cap",
        "timeout",
        "empty_observation",
        "malformed_tool",
        "forbidden",
        "eligibility_blocked",
        "tool_error",
        "awaiting_approval",
        "missing_transfer",
    }
)


def _next_run_id(db: Session, prefix: str = "RUN") -> str:
    """Next zero-padded id for this prefix only (ignore MAR-/smoke ids)."""
    rows = db.execute(
        select(RunRecord.run_id).where(RunRecord.run_id.like(f"{prefix}-%"))
    ).scalars().all()
    number = 0
    for rid in rows:
        suffix = str(rid).rsplit("-", 1)[-1]
        if suffix.isdigit():
            number = max(number, int(suffix))
    return f"{prefix}-{number + 1:06d}"


def _policy_id_for(goal: str) -> str:
    """Pick the policy the question is about. Cancellation uses P02, or P01 before settlement."""
    lower = goal.lower()
    if any(w in lower for w in ("fraud", "unauthoris", "unauthoriz")):
        return "P05"
    if any(w in lower for w in ("domestic", "inr", "rupee", "neft", "imps", "rtgs")):
        return "P04"
    if "recover" in lower:
        return "P03"
    if "cancel" in lower and any(w in lower for w in ("scheduled", "pending", "not yet")):
        return "P01"
    return "P02"


def _needs_transfer(goal: str) -> bool:
    lower = goal.lower()
    return any(k in lower for k in ("recover", "recovery", "eligibility"))


def classify_intent(goal: str) -> str:
    """policy | check | raise | missing_transfer. Writes only when the goal says raise."""
    lower = (goal or "").lower()
    transfer_id = _TRANSFER_ID.search(goal or "")
    if _needs_transfer(lower):
        if transfer_id is None:
            return "missing_transfer"
        if "raise" in lower:
            return "raise"
        return "check"
    return "policy"


def _plan_for_goal(goal: str) -> list[dict[str, Any]]:
    """Deterministic plan from the goal. No default transfer id."""
    intent = classify_intent(goal)
    if intent == "missing_transfer":
        return []

    policy_id = _policy_id_for(goal)
    policy_step = {
        "tool": "get_policy",
        "kind": "read",
        "arguments": {"question": goal, "policy_id": policy_id},
    }
    if intent == "policy":
        return [{**policy_step, "step": 1}]

    match = _TRANSFER_ID.search(goal)
    transfer_id = match.group(0).upper() if match else ""
    steps: list[dict[str, Any]] = [
        {
            "step": 1,
            "tool": "search_transactions",
            "kind": "read",
            "arguments": {"reference": transfer_id},
        },
        {**policy_step, "step": 2},
        {
            "step": 3,
            "tool": "check_recovery_eligibility",
            "kind": "read",
            "arguments": {"transfer_id": transfer_id},
        },
    ]
    if intent == "raise":
        steps.extend(
            [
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
                        "customer_id": "",
                        "case_id": "",
                        "transfer_id": transfer_id,
                    },
                },
            ]
        )
    return steps


def _run_status(steps: list[dict[str, Any]], paused_at: int | None, stop_reason: str) -> str:
    if paused_at is not None:
        return "awaiting_approval"
    if stop_reason and stop_reason != "completed":
        return "stopped"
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

    intent = classify_intent(text)
    plan = _plan_for_goal(text)
    # Plan artifact must exist before any tool runs.
    plan_artifact = {
        "goal": text,
        "intent": intent,
        "created_at": clock.now().isoformat(),
        "steps": plan,
        "available_tools": sorted(REGISTRY.keys()),
        "max_iterations": MAX_ITERATIONS,
    }

    run_id = _next_run_id(db)
    steps: list[dict[str, Any]] = []
    check_id = ""
    eligible = False
    paused_at: int | None = None
    stop_reason = "completed"
    iterations = 0

    if intent == "missing_transfer":
        steps.append(
            {
                "step": 1,
                "tool": "none",
                "kind": "read",
                "arguments": {},
                "status": "error",
                "observation": "A transfer id (TRF-…) is required before recovery can be checked.",
            }
        )
        stop_reason = "missing_transfer"

    for item in plan:
        iterations += 1
        if iterations > MAX_ITERATIONS:
            stop_reason = "iteration_cap"
            break

        tool = item["tool"]
        args = dict(item["arguments"])
        if tool == "raise_recovery_request" and check_id:
            args["check_id"] = check_id

        if tool in WRITE_TOOLS:
            if tool == "raise_recovery_request" and not (check_id and eligible):
                steps.append(
                    {
                        "step": item["step"],
                        "tool": tool,
                        "kind": "write",
                        "arguments": args,
                        "status": "skipped",
                        "observation": "blocked · no prior eligible check",
                        "authorization": "denied",
                    }
                )
                stop_reason = "eligibility_blocked"
                for later in plan:
                    if later["step"] > item["step"]:
                        steps.append(
                            {
                                "step": later["step"],
                                "tool": later["tool"],
                                "kind": later["kind"],
                                "arguments": later["arguments"],
                                "status": "skipped",
                                "observation": "stopped · eligibility gate",
                            }
                        )
                break

            steps.append(
                {
                    "step": item["step"],
                    "tool": tool,
                    "kind": "write",
                    "arguments": args,
                    "status": "awaiting_approval",
                    "observation": "waiting for your approval",
                    "authorization": "pending_human",
                }
            )
            paused_at = item["step"]
            stop_reason = "awaiting_approval"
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
            steps.append(
                {
                    "step": item["step"],
                    "tool": tool,
                    "kind": "read",
                    "arguments": args,
                    "status": "error",
                    "observation": "malformed_tool · unknown tool",
                }
            )
            stop_reason = "malformed_tool"
            break

        try:
            result = call_tool(tool, db, user, _with_request_id(tool, args, request_id))
            if tool == "check_recovery_eligibility":
                check_id = result.get("check_id", "")
                eligible = bool(result.get("eligible"))
            if tool == "search_transactions":
                items = result.get("items") or []
                if len(items) == 1 and items[0].get("customer_id"):
                    customer_id = items[0]["customer_id"]
                    for later in plan:
                        if later["tool"] == "send_notification":
                            later["arguments"]["customer_id"] = customer_id
            steps.append(
                {
                    "step": item["step"],
                    "tool": tool,
                    "kind": "read",
                    "arguments": args,
                    "status": "ok",
                    "observation": _summarise(tool, result),
                    "result": result,
                    "authorization": "allowed",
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
                stop_reason = "eligibility_blocked"
                break
        except ServiceError as exc:
            reason = "forbidden" if exc.status_code in {401, 403} else "tool_error"
            steps.append(
                {
                    "step": item["step"],
                    "tool": tool,
                    "kind": "read",
                    "arguments": args,
                    "status": "error",
                    "observation": f"{exc.code}: {exc.message}",
                    "authorization": "denied" if reason == "forbidden" else "allowed",
                }
            )
            paused_at = None
            stop_reason = reason
            break

    status = _run_status(steps, paused_at, stop_reason)
    payload = {
        "goal": text,
        "plan": [
            f"{s['step']} {s['tool']}" + (" (write)" if s["kind"] == "write" else "")
            for s in plan
        ],
        "plan_steps": plan,
        "plan_artifact": plan_artifact,
        "steps": steps,
        "status": status,
        "approve_step": paused_at,
        "stop_reason": stop_reason if status != "awaiting_approval" else "awaiting_approval",
        "iteration_count": iterations,
        "max_iterations": MAX_ITERATIONS,
        "available_tools": sorted(REGISTRY.keys()),
        "principal": user.user_id,
        "created_at": clock.now().isoformat(),
        "intent": intent,
        "final_answer": _final_answer(steps, stop_reason if paused_at is None else "awaiting_approval"),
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
    if tool in {
        "check_recovery_eligibility",
        "raise_recovery_request",
        "send_notification",
        "get_policy",
    }:
        return {**args, "request_id": request_id}
    return args


def _final_answer(steps: list[dict[str, Any]], stop_reason: str) -> str:
    if stop_reason == "missing_transfer":
        return "A transfer id (TRF-…) is required before recovery can be checked."
    if stop_reason == "awaiting_approval":
        return "Waiting for approval before a write."
    for step in reversed(steps):
        result = step.get("result") or {}
        if step.get("tool") == "get_policy" and result.get("answer"):
            return str(result["answer"])
        if step.get("tool") == "check_recovery_eligibility" and step.get("observation"):
            return str(step["observation"])
        if step.get("status") == "error" and step.get("observation"):
            return str(step["observation"])
    if steps:
        return str(steps[-1].get("observation") or "")
    return ""


def _summarise(tool: str, result: dict[str, Any]) -> str:
    if tool == "search_transactions":
        count = result.get("count", 0)
        items = result.get("items") or []
        if count == 1:
            row = items[0]
            return f"1 match · {row['transfer_id']} · {row['status']}"
        return f"{count} matches"
    if tool == "get_policy":
        pid = result.get("policy_id") or (result.get("citations") or ["?"])[0]
        version = result.get("version") or ""
        status = str(result.get("approval_status") or "approved").lower()
        return f"{pid} v{version} · {status}".strip()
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
    eligible = False
    for s in steps:
        result = s.get("result") or {}
        if s.get("tool") == "check_recovery_eligibility":
            check_id = result.get("check_id") or check_id
            eligible = bool(result.get("eligible"))
        if s.get("tool") == "raise_recovery_request" and s.get("status") == "ok":
            case_id = result.get("case_id") or case_id

    args = dict(target.get("arguments") or {})
    if target["tool"] == "raise_recovery_request":
        if not (check_id and eligible):
            raise ServiceError(
                "ELIGIBILITY_REQUIRED",
                "Cannot raise recovery without a prior eligible check.",
                status_code=422,
            )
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
    target["authorization"] = "approved"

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
        payload["stop_reason"] = "awaiting_approval"
    else:
        payload["approve_step"] = None
        payload["status"] = "completed"
        payload["stop_reason"] = "completed"

    payload["steps"] = steps
    payload["final_answer"] = _final_answer(steps, str(payload.get("stop_reason") or ""))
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
    payload["stop_reason"] = reason if reason in STOP_REASONS else "user_stop"
    payload["approve_step"] = None
    run.payload = payload
    if commit:
        db.commit()
    return {"run_id": run.run_id, "status": "stopped", "stop_reason": payload["stop_reason"]}
