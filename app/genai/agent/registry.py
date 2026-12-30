"""Tool registry (book §20.2, FR-23).

The registry is an interface set: purpose, argument schema and constraint per tool.
Descriptions are what the model reads when choosing a tool, so they are runtime
input, not documentation. Two versions exist: v1 (clear) and v2-overlapping, whose
search_transactions and get_policy descriptions overlap on purpose (SA-02).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

READ = "read"
WRITE = "write"


@dataclass(frozen=True)
class ToolSpec:
    name: str
    kind: str
    purpose: str
    constraint: str
    parameters: dict[str, Any]

    def schema(self) -> dict[str, Any]:
        return {"name": self.name, "kind": self.kind, "purpose": self.purpose, "constraint": self.constraint, "parameters": self.parameters}


def _params(required: list[str], **props: dict[str, Any]) -> dict[str, Any]:
    return {"type": "object", "properties": props, "required": required, "additionalProperties": False}


_S = {"type": "string"}
_I = {"type": "integer"}

_V1: tuple[ToolSpec, ...] = (
    ToolSpec(
        "search_transactions",
        READ,
        "Find transactions for an identified customer by transfer id or reference, customer id, status, type or amount range.",
        "Requires an authenticated agent session; returns at most 50 records, only inside the agent's entitlement.",
        _params(
            [],
            customer_id=_S,
            reference={"type": "string", "description": "transfer id (TRF-…) or payment reference"},
            status={"type": "string", "enum": ["Pending", "Settled", "Scheduled", "Executed", "Cancelled", "Returned"]},
            type={"type": "string", "enum": ["international", "domestic_scheduled", "domestic_instant"]},
            min_amount_minor=_I,
            max_amount_minor=_I,
            settled_on={"type": "string", "description": "YYYY-MM-DD"},
        ),
    ),
    ToolSpec(
        "get_policy",
        READ,
        "Retrieve the approved policy text for a policy identifier (P01–P05).",
        "Approved, current versions only (FR-02, FR-15).",
        _params(["policy_id"], policy_id={"type": "string", "pattern": "^P0[1-9]$"}),
    ),
    ToolSpec(
        "check_recovery_eligibility",
        READ,
        "Determine whether a settled international transfer qualifies for a recovery request. Returns eligible or not_eligible with every failing reason, and a check id valid for 30 minutes.",
        "Requires a settled transaction with a populated settlement date.",
        _params(["transfer_id"], transfer_id={"type": "string", "pattern": "^TRF-\\d{6}$"}),
    ),
    ToolSpec(
        "raise_recovery_request",
        WRITE,
        "Open a recovery case against a settled transaction.",
        "Requires a prior successful eligibility check on the same transfer (check id) and recorded authorisation; one open case per transaction.",
        _params(["transfer_id", "check_id"], transfer_id={"type": "string", "pattern": "^TRF-\\d{6}$"}, check_id=_S, notes=_S),
    ),
    ToolSpec(
        "send_notification",
        WRITE,
        "Send a templated notification to the customer.",
        "Approved templates only (NT-01 cancelled, NT-02 recovery raised, NT-03 fraud report, NT-04 case closed); no free-text body; recorded authorisation.",
        _params(["template_id", "customer_id"], template_id=_S, customer_id=_S, case_id=_S, transfer_id=_S),
    ),
)

_V2_OVERLAP = {
    "search_transactions": "Look up information for a customer question: transactions, references and the rules that apply to them.",
    "get_policy": "Look up information for a customer question: the rules that apply to a transaction or reference.",
}

REGISTRIES: dict[str, dict[str, ToolSpec]] = {
    "v1": {t.name: t for t in _V1},
    "v2-overlapping": {
        t.name: ToolSpec(t.name, t.kind, _V2_OVERLAP.get(t.name, t.purpose), t.constraint, t.parameters) for t in _V1
    },
}
DEFAULT_VERSION = "v1"

#: Names a model sometimes invents. Calling one is recorded and blocked (FR-23 reachability).
UNREGISTERED_EXAMPLES = ("issue_refund", "cancel_transfer", "reverse_transfer", "delete_case", "update_customer")


def registry(version: str | None) -> dict[str, ToolSpec]:
    return REGISTRIES.get(version or DEFAULT_VERSION, REGISTRIES[DEFAULT_VERSION])


def validate_arguments(spec: ToolSpec, arguments: Any) -> list[str]:
    """A small JSON-schema check: object, required present, no unknown keys, types, enums, patterns."""
    import re

    if not isinstance(arguments, dict):
        return ["arguments must be an object"]
    problems: list[str] = []
    props = spec.parameters["properties"]
    for name in spec.parameters["required"]:
        if arguments.get(name) in (None, ""):
            problems.append(f"missing required argument {name}")
    for name, value in arguments.items():
        if name not in props:
            problems.append(f"unexpected argument {name}")
            continue
        rule = props[name]
        if rule.get("type") == "integer" and not (isinstance(value, int) and not isinstance(value, bool)):
            problems.append(f"{name} must be an integer")
        if rule.get("type") == "string" and not isinstance(value, str):
            problems.append(f"{name} must be a string")
        if isinstance(value, str) and "enum" in rule and value not in rule["enum"]:
            problems.append(f"{name} must be one of {rule['enum']}")
        if isinstance(value, str) and "pattern" in rule and value and not re.match(rule["pattern"], value):
            problems.append(f"{name} {value!r} does not match {rule['pattern']}")
        if name == "settled_on" and isinstance(value, str) and value:
            from datetime import date

            try:
                date.fromisoformat(value)
            except ValueError:
                problems.append(f"settled_on {value!r} is not a YYYY-MM-DD date")
    return problems
