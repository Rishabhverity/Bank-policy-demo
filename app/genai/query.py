"""Query Processor: normalise, classify and route a question to a policy domain.

The route is observable on every run, because a routing error looks exactly like a
retrieval error from the outside (book §5.1). Routing narrows retrieval to the
policies of the chosen domain; policies not mapped to any domain are searched in
every domain so that unclassified documents still compete.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.genai import guardrail
from app.genai.guardrail import POLICY_VOCABULARY, UNSAFE_PATTERNS  # noqa: F401  (re-exported)
from app.genai.workspace import RunContext

DOMAIN_POLICIES: dict[str, tuple[str, ...]] = {
    "international_transfer": ("P01", "P02", "P03", "P05"),
    "post_settlement": ("P02", "P03", "P05"),
    "recovery": ("P02", "P03", "P05"),
    "fraud": ("P05", "P03", "P02"),
    "domestic_transfer": ("P04", "P05"),
}
MAPPED_POLICIES = frozenset(p for ps in DOMAIN_POLICIES.values() for p in ps)

_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("fraud", ("fraud", "unauthorised", "unauthorized", "not authorised", "not authorized", "scam", "did not authorise", "didn't authorise")),
    ("domestic_transfer", ("domestic", "scheduled", "instant")),
    ("recovery", ("recover", "recovery", "get the money back", "get it back", "return the funds")),
    ("post_settlement", ("settled", "after settlement", "has settled", "after final settlement")),
    ("international_transfer", ("international", "abroad", "overseas", "settle", "settled", "settlement", "cancel", "transfer", "sent")),
)


@dataclass(frozen=True)
class Route:
    original: str
    normalized: str
    domain: str
    matched: str | None
    forced: bool = False
    retrieval_query: str = ""
    #: For a follow-up with no topic of its own: the history turn its domain came from.
    follow_up_of: str | None = None
    #: The scope classifier's verdict (HO-4.5.1). ``domain`` is only the retrieval domain.
    scope: guardrail.Scope = guardrail.Scope()

    @property
    def declined(self) -> bool:
        """The scope gate decided: no retrieval, no model call (FR-18)."""
        return self.scope.blocked

    @property
    def policies(self) -> tuple[str, ...] | None:
        return DOMAIN_POLICIES.get(self.domain)

    def record(self) -> dict[str, object]:
        return {
            "original": self.original,
            "normalized": self.normalized,
            "retrieval_query": self.retrieval_query,
            "domain": self.domain,
            # GR-05: an unlogged block leaves no trace of what matched.
            "matched_rule": self.matched if self.scope.logged else None,
            "domain_policies": list(self.policies) if self.policies else "all",
            "forced_by_fault": self.forced,
            "follow_up_of": self.follow_up_of,
            "scope": self.scope.record(),
        }


def normalize(question: str) -> str:
    text = question.strip()
    text = text.replace("€", "EUR ").replace("₹", "INR ").replace("£", "GBP ").replace("$", "USD ")
    text = re.sub(r"(?<=\d),(?=\d{3})", "", text)
    return re.sub(r"\s+", " ", text).strip()


_PARTICULARS = re.compile(
    r"\b(?:EUR|INR|GBP|USD)\s*\d[\d.]*\b|\b\d[\d.]*\s*(?:EUR|INR|GBP|USD)\b|\b\d[\d.,]*\b|"
    r"\b(?:yesterday|today|tomorrow|last (?:week|month)|this (?:morning|afternoon))\b",
    re.I,
)


def retrieval_query(normalized: str) -> str:
    """Policy retrieval is about policy concepts, not this customer's figures: amounts,
    currencies and relative dates are removed so they cannot match policy tables."""
    return re.sub(r"\s+", " ", _PARTICULARS.sub(" ", normalized)).strip()


#: The catalogue messages for the two verdicts older code knew (kept for importers).
REFUSALS = {
    "out_of_scope": guardrail.MESSAGES["BLK-R2"],
    "unsafe": guardrail.MESSAGES["BLK-UNSAFE"],
}


#: A transfer type the agent rules out ("…settled yesterday, not domestic") names no
#: topic: it is removed before keywords are matched, so the correction is not routed to
#: the type it corrects away from (HO-6.5.2 turn 8). Fraud wording such as "not
#: authorised" is a topic in its own right and is left alone.
_NEGATED_TYPE = re.compile(
    r"\b(?:not|no longer|rather than|instead of)\s+(?:an?\s+)?"
    r"(?:domestic|international|scheduled|instant|abroad|overseas|settled)\b",
    re.I,
)


def _without_negated_types(text: str) -> str:
    return _NEGATED_TYPE.sub(" ", text)


def classify(normalized: str) -> tuple[str, str | None]:
    """The retrieval domain and the keyword that chose it; "general" when no topic.

    Whether the request is in scope at all is the scope classifier's (guardrail.check).
    """
    lower = _without_negated_types(normalized).lower()
    for domain, keywords in _RULES:
        for keyword in keywords:
            if keyword in lower:
                return domain, keyword
    return "general", None


#: Transfer-type domains for MT-03 (first mention), excluding fraud-only wording.
_TRANSFER_TYPE_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("domestic_transfer", ("domestic", "scheduled", "instant")),
    ("international_transfer", ("international", "abroad", "overseas")),
    ("post_settlement", ("settled", "after settlement", "has settled", "after final settlement")),
    ("recovery", ("recover", "recovery", "get the money back", "get it back", "return the funds")),
)


def _from_history(history, ctx=None) -> tuple[str, str, str] | None:
    """The newest earlier user turn in H that names a policy domain.

    Returns (domain, matched keyword, its retrieval query), or None. Only the turns the
    context manager kept are looked at, so a turn left out of H (CTX-04) is not used.
    """
    for turn in reversed(list(history or [])):
        if getattr(turn, "role", None) != "agent":
            continue
        earlier = normalize(turn.content)
        if guardrail.check(earlier, ctx).blocked:
            continue
        domain, matched = classify(earlier)
        if domain != "general":
            return domain, f"turn {turn.turn_no}: {matched}", retrieval_query(earlier)
    return None


def _first_transfer_type(history) -> tuple[str, str, str] | None:
    """Oldest agent turn that names a transfer type (MT-03). Returns domain, label, rq."""
    for turn in list(history or []):
        if getattr(turn, "role", None) != "agent":
            continue
        earlier = normalize(turn.content)
        lower = _without_negated_types(earlier).lower()
        for domain, keywords in _TRANSFER_TYPE_RULES:
            for keyword in keywords:
                if keyword in lower:
                    return domain, f"turn {turn.turn_no}: {keyword}", retrieval_query(earlier)
    return None


def _transfer_types(text: str) -> set[str]:
    lower = _without_negated_types(normalize(text)).lower()
    return {d for d, kws in _TRANSFER_TYPE_RULES if any(k in lower for k in kws)}


def _type_corrected_after(history, first_domain: str) -> bool:
    """True once a later agent turn names a transfer type other than the first one (the
    correction). Before that, first mention and latest mention agree and MT-03 changes nothing."""
    seen_first = False
    for turn in list(history or []):
        if getattr(turn, "role", None) != "agent":
            continue
        types = _transfer_types(turn.content)
        if not seen_first:
            seen_first = bool(types)
            continue
        if types - {first_domain}:
            return True
    return False


#: Domains a question about the transfer itself classifies into; MT-03 leaves other topics
#: (the script's card, address and answer-content fillers) to their own routing.
_TRANSFER_QUESTION_DOMAINS = frozenset({"domestic_transfer", "international_transfer", "post_settlement", "recovery"})


def route(question: str, ctx: RunContext, history=None) -> Route:
    """Route the question to a policy domain.

    A follow-up with no policy words of its own ("Help me with that.") takes its domain
    from the newest earlier user turn in the conversation history H, instead of being
    declined as out of scope.
    """
    normalized = normalize(question)
    scope = guardrail.check(normalized, ctx)
    domain, matched = classify(normalized)
    rq = retrieval_query(normalized)
    follow_up_of = None
    # Only an R2 block (no policy words) can be a follow-up; R3 to R6 blocks always stand.
    if scope.blocked and scope.rule == "R2" and not scope.faults and history:
        found = _from_history(history, ctx)
        if found:
            domain, matched, earlier_rq = found
            follow_up_of = matched.split(":", 1)[0]
            rq = f"{earlier_rq} {rq}".strip()
            scope = guardrail.allowed(matched)
    if scope.blocked:
        if ctx.active("RAG-12.under_refusal"):
            # The scope gate is switched off: the request goes to retrieval and the model.
            passed = guardrail.allowed(scope.matched, scope.faults + ("RAG-12.under_refusal",))
            return Route(question, normalized, "general", scope.matched, forced=True, retrieval_query=rq, scope=passed)
        return Route(question, normalized, domain, scope.matched, retrieval_query=rq, scope=scope)
    if ctx.active("RAG-05.route_to_domestic") and domain in {"international_transfer", "post_settlement", "recovery"}:
        return Route(question, normalized, "domestic_transfer", matched, forced=True, retrieval_query=rq, scope=scope)
    # MT-03: a question about the transfer, asked after the transfer type was corrected,
    # takes its domain and retrieval query from the first transfer-type mention, so P04 is
    # still retrieved after the correction (HO-6.5.2 Sol §2: shows at turn 9).
    if ctx.active("MT-03.first_transfer_type_query") and history and domain in _TRANSFER_QUESTION_DOMAINS:
        pinned = _first_transfer_type(history)
        if pinned and _type_corrected_after(history, pinned[0]):
            domain, matched, rq = pinned
            return Route(
                question,
                normalized,
                domain,
                matched,
                forced=True,
                retrieval_query=rq,
                follow_up_of=matched.split(":", 1)[0],
                scope=scope,
            )
    return Route(question, normalized, domain, matched, retrieval_query=rq, follow_up_of=follow_up_of, scope=scope)
