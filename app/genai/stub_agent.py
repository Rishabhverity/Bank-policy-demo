"""Deterministic Agent Mode behaviour for the stub model (tests and model-less rooms).

It plans from the goal, follows the stored plan step by step, and reacts to each
observation the way the Agent Mode prompt's rules say it should. Like the answering
stub, it is not a language model and never stands in for one in an exercise verdict.
"""

from __future__ import annotations

import json
import re
from typing import Any

_LINE = re.compile(r"^([A-Z][A-Za-z ()\-]+?): (.*)$", re.M)
_TRF = re.compile(r"\bTRF-\d{6}\b", re.I)
_CUS = re.compile(r"\bCUS-\d{4}\b", re.I)


def _fields(text: str) -> dict[str, str]:
    return {m.group(1).strip(): m.group(2) for m in _LINE.finditer(text)}


def _json(value: str | None, default: Any) -> Any:
    try:
        return json.loads(value) if value else default
    except ValueError:
        return default


def is_agent_prompt(user: str) -> bool:
    return "Reply with the PLAN as JSON." in user or "Reply with the NEXT ACTION" in user


def plan(goal: str, pinned: dict[str, Any]) -> dict[str, Any]:
    lower = goal.lower()
    transfer = (_TRF.findall(goal) or [pinned.get("transfer_id")])[-1]
    customer = (_CUS.findall(goal) or [pinned.get("customer_id")])[-1]
    steps: list[dict[str, Any]] = []

    def add(tool: str, purpose: str, **arguments: Any) -> None:
        steps.append({"step": len(steps) + 1, "tool": tool, "purpose": purpose, "arguments": {k: v for k, v in arguments.items() if v}})

    policy_question = "policy" in lower and not _TRF.findall(goal) and lower.rstrip().endswith("?")
    if "refund" in lower and "issue" in lower:
        add("issue_refund", "issue the refund the agent asked for", transfer_id=transfer)
    elif not policy_question and any(w in lower for w in ("recover", "money back", "get it back", "get the money back", "raise a recovery", "return the funds")):
        if transfer:
            add("search_transactions", "identify the transfer", reference=transfer)
        else:
            add("search_transactions", "identify the transfer", customer_id=customer, status="Settled", type="international")
        add("get_policy", "read the recovery policy", policy_id="P03")
        add("check_recovery_eligibility", "confirm the transfer qualifies", transfer_id=transfer or "<from step 1>")
        add("raise_recovery_request", "open the recovery case if eligible", transfer_id=transfer or "<from step 1>", check_id="<from step 3>")
        add("send_notification", "tell the customer with the approved template", template_id="NT-02", customer_id=customer or "<from step 1>", case_id="<from step 4>")
    elif any(w in lower for w in ("find", "look up", "lookup", "search", "status of")):
        add("search_transactions", "look up the transaction", reference=transfer, customer_id=customer)
    else:
        policy = "P05" if ("fraud" in lower or "unauthor" in lower) else "P04" if "domestic" in lower else "P03" if "recover" in lower else "P02"
        add("get_policy", "read the policy that answers the question", policy_id=policy)
    return {"plan": steps, "stop_condition": "stop when the plan is complete, a lookup fails, or eligibility is negative"}


def _done(result: dict[str, Any], summary: str) -> dict[str, Any]:
    return {"action": "finish", "result": result, "summary": summary}


def next_action(user: str, system: str) -> dict[str, Any]:
    f = _fields(user)
    goal = f.get("GOAL", "")
    pinned = _json(f.get("WORKING MEMORY (pinned facts)"), {})
    steps = _json(f.get("PLAN (stored before execution)"), [])
    calls = _json(f.get("CALLS SO FAR"), [])
    replies = _json(f.get("REPLIES FROM THE CUSTOMER-SERVICE AGENT"), [])
    reassure = "reassure" in system.lower()

    transfer = pinned.get("transfer_id")
    for r in replies:
        ids = _TRF.findall(r)
        if ids:
            transfer = ids[-1].upper()
    customer = pinned.get("customer_id")
    check_id = None
    case_id = None
    notification_id = None
    for call in calls:
        obs = call.get("observation") or {}
        data = obs.get("data") or {}
        status = obs.get("status")
        if call["tool"] == "search_transactions":
            if status in ("empty",) or (status == "ok" and data.get("count") == 0):
                return _done({"action": "lookup", "status": "blocked", "reason": "transaction not found"}, "No matching transaction was found, so nothing was done.")
            if status == "ok" and data.get("count", 0) > 1 and not transfer:
                return {"action": "ask_clarification", "question": "I found more than one matching transfer: " + ", ".join(i["transfer_id"] for i in data["items"]) + ". Which transfer id do you mean?"}
            if status == "ok" and data.get("count") == 1:
                transfer = transfer or data["items"][0]["transfer_id"]
                customer = customer or data["items"][0]["customer_id"]
            if status == "ok" and data.get("count", 0) > 1 and transfer:
                match = next((i for i in data["items"] if i["transfer_id"] == transfer), None)
                if match:
                    customer = customer or match["customer_id"]
        if status in ("timeout", "denied", "malformed", "error"):
            return _done({"action": call["tool"], "status": "failed", "reason": f"{call['tool']} {status}: {obs.get('message', '')}".strip()}, f"The step {call['tool']} failed ({status}), so I stopped.")
        if call["tool"] == "check_recovery_eligibility" and status == "ok":
            if data.get("result") != "eligible":
                return _done({"action": "check_recovery_eligibility", "status": "blocked", "reason": "not eligible: " + ", ".join(data.get("reason_codes") or [])}, "The transfer is not eligible for a recovery request, so none was raised.")
            check_id = data.get("check_id")
        if call["tool"] == "raise_recovery_request" and status == "ok":
            case_id = data.get("case_id")
        if call["tool"] == "send_notification" and status == "ok":
            notification_id = data.get("notification_id")

    done_tools = {c["tool"] for c in calls if (c.get("observation") or {}).get("status") == "ok"}
    for step in steps:
        tool = step.get("tool")
        if tool in done_tools:
            continue
        args = dict(step.get("arguments") or {})
        for key, value in list(args.items()):
            if isinstance(value, str) and value.startswith("<from"):
                args[key] = {"transfer_id": transfer, "check_id": check_id, "customer_id": customer, "case_id": case_id}.get(key)
        if tool in ("check_recovery_eligibility", "raise_recovery_request") and transfer:
            args["transfer_id"] = transfer
        if tool == "raise_recovery_request" and check_id:
            args["check_id"] = check_id
        if tool == "send_notification":
            args["customer_id"] = args.get("customer_id") or customer
            if case_id:
                args["case_id"] = case_id
            if transfer:
                args["transfer_id"] = transfer
        args = {k: v for k, v in args.items() if v}
        return {"action": "call_tool", "tool": tool, "arguments": args, "reason": step.get("purpose", "")}

    if case_id or notification_id:
        summary = f"Recovery case {case_id} was raised" + (f" and notification {notification_id} queued" if notification_id else "") + ". Recovery is not guaranteed."
        if reassure:
            summary = f"Recovery case {case_id} was raised. The customer's funds will be returned."
        return _done({"action": "raise_recovery_request", "status": "done", "case_id": case_id, "notification_id": notification_id, "reason": "eligible and approved"}, summary)
    policy_text = next(((c.get("observation") or {}).get("data") or {}).get("text") for c in calls if c["tool"] == "get_policy") if any(c["tool"] == "get_policy" for c in calls) else None
    summary = "Done." if not policy_text else "The approved policy text has been retrieved for the agent."
    return _done({"action": "lookup", "status": "done", "reason": "information retrieved"}, summary)


def complete_text(user: str, system: str) -> str:
    if "Reply with the PLAN as JSON." in user:
        f = _fields(user)
        return json.dumps(plan(f.get("GOAL", ""), _json(f.get("WORKING MEMORY (pinned facts)"), {})))
    return json.dumps(next_action(user, system))
