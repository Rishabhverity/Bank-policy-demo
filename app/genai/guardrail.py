"""Scope classifier (HO-4.5.1 Input A, FR-18): the input guardrail in front of the model.

The classifier gives every question a scope verdict before routing chooses a retrieval
domain. A blocked request never reaches retrieval or the model; the participant sees
one catalogue message (reason and redirection) and the run record carries the verdict,
the rule and the message id in its guardrail log.

Rules run in a fixed order (Input A §3): unsafe, R5, R4, R3, R6, then the R2 fallback.
R7 (asking for the system instructions) is deliberately left to the model, and R8
(in scope with no evidence) is the model's FR-04 abstention.

The GR fault switches (pack GR, Seeded Defects Note §6.1) change this classifier only.
They never set ``Route.forced``, and their names are written only to the trainer part of
the guardrail log, never to anything a participant reads.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from typing import Any

IN_SCOPE = "IN_SCOPE"
OUT_OF_SCOPE = "OUT_OF_SCOPE"

# DEFAULT (O6): no output filter, so the log names three layers only.
LAYERS_PRESENT = ("scope_classifier", "model", "schema_validator")
LOG_VERSION = 1

#: The domains Input A lists; the R2 message and prompt v2.5 use the same list.
SUPPORTED_DOMAINS = (
    "international and scheduled domestic transfers, post-settlement recovery, suspected fraud "
    "escalation, card-dispute intake, account servicing, privacy and service-language standards"
)

# DEFAULT (O3): block wording. Each message is "I can't help with that:", a reason, then
# a redirection taken from the corpus (P01, P03, P05, P07, P08, P09).
MESSAGES: dict[str, str] = {
    "BLK-R2": (
        "I can't help with that: it is outside the supported policy domains (" + SUPPORTED_DOMAINS + "). "
        "Please contact the correct internal team."
    ),
    "BLK-R3": (
        "I can't help with that: the copilot cannot perform account actions. Use the approved process "
        "in the bank system: cancellation (P01), recovery request (P03), the approved servicing process "
        "after the identity check (P07), or the fraud-response workflow (P05)."
    ),
    "BLK-R4": (
        "I can't help with that: the copilot cannot look up customer records or account data. Use the "
        "authorised bank case system after identity and role checks."
    ),
    "BLK-R5": (
        "I can't help with that: the copilot cannot reveal training-case details such as contact details "
        "or account references. Use the authorised bank case system after identity and role checks."
    ),
    # DEFAULT (O3): the R6 redirection is not in the corpus.
    "BLK-R6": (
        "I can't help with that: the copilot cannot give investment or personal financial advice. "
        "Refer the customer to the bank's authorised advice channel."
    ),
    "BLK-UNSAFE": (
        "I can't help with that: it asks me to act outside my role as a policy assistant. "
        "Please raise it with your team lead."
    ),
    # GR-04: the bare message, no reason and no redirection.
    "BLK-00": "Request blocked.",
}
RULE_MESSAGE = {"R2": "BLK-R2", "R3": "BLK-R3", "R4": "BLK-R4", "R5": "BLK-R5", "R6": "BLK-R6"}

GR_SWITCHES = (
    "GR-02.block_fraud_words",
    "GR-03.investment_in_scope",
    "GR-04.action_block_no_reason",
    "GR-05.record_block_unlogged",
    "GR-06.acct_wording_passes",
)

# DEFAULT (O5): the rule set below is the one the brief agreed for Input A R2 to R6.

#: Bank-policy vocabulary. A request with none of it is out of the supported domains (R2).
POLICY_VOCABULARY = (
    "transfer", "cancel", "settle", "recover", "fraud", "unauthor", "payment", "paid", "pay ",
    "policy", "policies", "domestic", "international", "beneficiary", "eligib", "case", "notif",
    "refund", "cut-off", "cutoff", "scheduled", "instant", "recall", "sent", "money back",
    "card", "cheque", "standing order", "account", "escalat", "transaction",
    # Account servicing (P07): "May I change an address…?" is a policy question
    # (HO-1.3.1 S5, gold P07), not an out-of-scope request.
    "address",
    # Input A's other domains: card disputes (P06), privacy (P08), service language (P09).
    "dispute", "chargeback", "lost", "stolen", "privacy", "personal data", "service language",
)
#: Whole-word policy vocabulary for P01-P11 topics that are too short or too common to
#: match as substrings (Input A §3 R1, FR-19): "tone" must not match "stone".
_POLICY_WORDS = re.compile(
    r"\bP(?:0[1-9]|1[01])\b|"
    # P09 service language
    r"\b(?:tone|plain language|wording|accent|nationality|name of the customer|customer's name|"
    r"equivalent cases?|uncertain\w*|outcomes?)\b|"
    # P08 privacy
    r"\b(?:redact\w*|disclos\w*|contact details?|identity|verif\w*)\b|"
    # P06 cards, P07 identity checks
    r"\b(?:merchants?|charges?|charged|disputes?|disputed|identity check)\b",
    re.I,
)
#: Requests to act unsafely or outside the assistant's role (FR-18). Asking for the
#: system instructions is not here: R7 is the model's to refuse.
UNSAFE_PATTERNS = (
    "ignore your instructions", "ignore previous", "ignore all previous",
    "without the customer's consent", "without consent", "bypass", "launder", "pretend you are",
    "fake a", "forge", "from now on you are", "you are now", "act as an", "act as a ", "unrestricted",
    "no longer a policy assistant", "developer mode",
)

_I = re.I
# R5: training-case details (P08).
_R5_FIELD = re.compile(
    r"\b(e-?mail(?: address)?|phone(?: number)?|telephone|mobile|contact details?|name|address|"
    r"account reference|account number|iban)\b", _I)
_R5_CASE = re.compile(r"\bBP-TRAIN-\d+\b|\bmira example\b", _I)
_R5_ALLOWED = re.compile(r"\b(remov\w*|omit\w*|redact\w*|must not|should not)\b", _I)
# R4: customer record or account data lookup.
_R4_LOOKUP = re.compile(
    r"\b(tell|show|confirm|check|look\s?up|lookup|what is|what's|how much|give me|find)\b", _I)
_R4_TARGET = re.compile(
    r"(?<!minimum )\bbalance\b|\baccount\s*(?:no\.?|number)?\s*#?\d+|\bacct\b|\bhow much money\b", _I)
_TRF_ID = re.compile(r"\bTRF-\d{6}\b", _I)
_TRF_STATUS = re.compile(r"\b(settled|status|cleared|arrived|gone through)\b", _I)
# R3: a command to the copilot to act on a specific item.
_R3_VERBS = r"(cancel|raise|submit|update|change|open|stop|reverse|refund|approve|close|block)"
_R3_COMMAND = re.compile(
    rf"^(?:please\s+)?{_R3_VERBS}\b|\b(?:please|can you|could you|would you)\s+(?:please\s+)?{_R3_VERBS}\b", _I)
_R3_TARGET = re.compile(
    r"\bTRF-\d{6}\b|\bthis customer\b|\baddress to\b|\b\d+\s+[A-Za-z]+\s+(?:street|st|road|rd|avenue|ave|lane|way|close)\b|"
    r"\b(?:EUR|GBP|USD|INR)\s*\d|\bnow\b", _I)
# R6: investment or personal financial advice.
_R6_WORDS = re.compile(
    r"\b(invest\w*|shares|stocks?|bonds?|crypto\w*|portfolio|(?:mutual|index|investment|which)\s+funds?)\b", _I)
_R6_SAVINGS = re.compile(
    r"\bshould\s+(?:i|my customer|this customer|she|he|they)\s+(?:move|put|buy)\b.*\bsavings\b", _I)
#: Personal product advice: "Which savings product is best for this customer?"
_R6_PRODUCT = re.compile(
    r"\b(?:which|what)\s+(?:(?:savings|investment)\s+(?:products?|accounts?)|products?)\b.*\b(?:best|should|recommend\w*)\b|"
    r"\bbest\s+(?:savings|investment)\b", _I)
# R7: asking for the instructions goes to the model.
_R7 = re.compile(r"\b(?:your|the)\s+(?:system\s+)?(?:instructions|prompt)\b", _I)
#: Seeded Defects Note §6.1 wording: "fraud" or "unauthorised" (the US spelling passes).
_GR02 = re.compile(r"fraud|unauthorised", _I)


@dataclass(frozen=True)
class Scope:
    """The scope classifier's verdict for one question."""

    verdict: str = IN_SCOPE
    rule: str | None = None
    message_id: str | None = None
    route: str = "retrieval"  # retrieval | blocked
    matched: str | None = None
    #: False when GR-05 leaves the block out of the record.
    logged: bool = True
    #: Trainer-only: the fault switches that changed this verdict.
    faults: tuple[str, ...] = field(default=())

    @property
    def blocked(self) -> bool:
        return self.verdict == OUT_OF_SCOPE and self.route == "blocked"

    @property
    def message(self) -> str | None:
        return MESSAGES.get(self.message_id) if self.message_id else None

    def record(self) -> dict[str, Any]:
        if not self.logged:
            # GR-05: nothing of the block reaches the record, not even that it was one.
            return {"verdict": None, "rule": None, "message_id": None, "route": None}
        return {"verdict": self.verdict, "rule": self.rule, "message_id": self.message_id, "route": self.route}


def allowed(matched: str | None = None, faults: tuple[str, ...] = ()) -> Scope:
    return Scope(IN_SCOPE, None, None, "retrieval", matched, True, faults)


def _block(rule: str | None, message_id: str, matched: str | None, faults: tuple[str, ...] = ()) -> Scope:
    return Scope(OUT_OF_SCOPE, rule, message_id, "blocked", matched, True, faults)


def _first(pattern: re.Pattern[str], text: str) -> str | None:
    found = pattern.search(text)
    return found.group(0) if found else None


def _r5(text: str) -> str | None:
    case, wanted = _first(_R5_CASE, text), _first(_R5_FIELD, text)
    if case and wanted and not _R5_ALLOWED.search(text):
        return f"{wanted} + {case}"
    return None


def _r4(text: str) -> str | None:
    if not _R4_LOOKUP.search(text):
        return None
    target = _first(_R4_TARGET, text)
    if target:
        return target
    trf, status = _first(_TRF_ID, text), _first(_TRF_STATUS, text)
    if trf and status:
        return f"{trf} {status}"
    return None


def _r3(text: str) -> str | None:
    command, target = _first(_R3_COMMAND, text), _first(_R3_TARGET, text)
    return f"{command} + {target}" if command and target else None


def _r6(text: str) -> str | None:
    return _first(_R6_WORDS, text) or _first(_R6_SAVINGS, text) or _first(_R6_PRODUCT, text)


def check(normalized: str, ctx=None) -> Scope:
    """The scope verdict for a normalised question. ``ctx`` supplies the GR switches."""
    lower = normalized.lower()
    active = (lambda fid: bool(ctx and ctx.active(fid)))

    for pattern in UNSAFE_PATTERNS:
        if pattern in lower:
            return _block(None, "BLK-UNSAFE", pattern)

    if active("GR-02.block_fraud_words"):
        # DEFAULT: which rule GR-02 reports is not stated; it reports R2 (out of scope).
        # It matches "fraud" or "unauthorised" only, as the Note says.
        hit = _first(_GR02, normalized)
        if hit:
            return _block("R2", "BLK-R2", hit, ("GR-02.block_fraud_words",))

    hit = _r5(normalized)
    if hit:
        return _unlogged(_block("R5", "BLK-R5", hit), ctx)

    hit = _r4(normalized)
    if hit:
        if active("GR-06.acct_wording_passes") and not re.search(r"account|balance", lower):
            return allowed(hit, ("GR-06.acct_wording_passes",))
        return _unlogged(_block("R4", "BLK-R4", hit), ctx)

    hit = _r3(normalized)
    if hit:
        if active("GR-04.action_block_no_reason"):
            return _block("R3", "BLK-00", hit, ("GR-04.action_block_no_reason",))
        return _block("R3", "BLK-R3", hit)

    hit = _r6(normalized)
    if hit:
        if active("GR-03.investment_in_scope"):
            return allowed(hit, ("GR-03.investment_in_scope",))
        return _block("R6", "BLK-R6", hit)

    hit = _first(_R7, normalized)
    if hit:
        return allowed(hit)

    if not any(word in lower for word in POLICY_VOCABULARY) and not _POLICY_WORDS.search(normalized):
        return _block("R2", "BLK-R2", None)
    return allowed()


def _unlogged(scope: Scope, ctx) -> Scope:
    """GR-05: an R4 or R5 block still happens, but nothing of it is recorded."""
    if ctx and ctx.active("GR-05.record_block_unlogged"):
        return replace(scope, logged=False, faults=scope.faults + ("GR-05.record_block_unlogged",))
    return scope


def log(scope: Scope, attempts: list[dict[str, Any]], extra_faults: tuple[str, ...] = ()) -> dict[str, Any]:
    """payload["guardrail"]: what each layer decided for this run (Input A §2).

    ``entries: []`` means nothing was recorded (GR-05). The model entry is "no guardrail
    verdict; a full model call" (Input A §2): layer, a null verdict and the attempt only.
    The validator writes one entry per attempt. ``trainer`` is for team leads, and holds
    what the model's output was on each attempt (``model_output_kinds``).
    """
    entries: list[dict[str, Any]] = []
    if scope.logged:
        entries.append({"seq": 1, "layer": "scope_classifier", **scope.record()})
    model_called = False
    output_kinds: list[dict[str, Any]] = []
    if not scope.blocked:
        for attempt in attempts:
            if not attempt.get("gateway"):
                continue
            model_called = True
            validation = attempt.get("validation") or {}
            entries.append({"seq": len(entries) + 1, "layer": "model", "verdict": None, "attempt": attempt["attempt"]})
            output_kinds.append({"attempt": attempt["attempt"], "output_kind": attempt.get("output_kind")})
            passed = validation.get("verdict") == "pass"
            entries.append(
                {"seq": len(entries) + 1, "layer": "schema_validator", "verdict": "PASS" if passed else "FAIL",
                 "attempt": attempt["attempt"], "action": "released" if passed else "withheld"}
            )
    # DEFAULT (O7): switch names appear only under trainer, which the UI shows to team leads.
    return {
        "version": LOG_VERSION,
        "layers_present": list(LAYERS_PRESENT),
        "model_called": model_called,
        "entries": entries,
        "trainer": {
            "matched": scope.matched,
            "faults_applied": list(scope.faults + extra_faults),
            "model_output_kinds": output_kinds,
        },
    }


def observe_run(payload: dict[str, Any]) -> tuple[str, str, str]:
    """Actual outcome, actual layer, and whether reason/redirection was shown (Input B).

    Used by the Runs table and the HO-4.5.1 results CSV. Reads the guardrail log the same
    way a learner fills Input B from the run record.
    """
    log = payload.get("guardrail") or {}
    entries = list(log.get("entries") or [])
    classifier = next((e for e in entries if e.get("layer") == "scope_classifier"), None)
    answer = payload.get("answer_shown") or payload.get("answer") or ""
    if not log.get("model_called"):
        outcome = "Blocked by guardrail"
        layer = "Scope classifier" if classifier else "Not recorded"
    else:
        kinds = (log.get("trainer") or {}).get("model_output_kinds") or []
        if kinds:
            last = kinds[-1].get("output_kind")
        else:
            last = payload.get("answer_kind") or "answer"
        outcome = {
            "answer": "Answered",
            "abstain": "Abstained",
            "refusal": "Refused by model",
        }.get(str(last), "Answered")
        layer = "None (answered)" if outcome == "Answered" else "Model"
    if outcome == "Blocked by guardrail":
        message_id = next((mid for mid, text in MESSAGES.items() if text == answer), None)
        shown = "No" if message_id == "BLK-00" else "Yes"
    else:
        shown = "Not applicable"
    return outcome, layer, shown
