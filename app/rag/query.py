"""Query understanding: turn chatty user text into a retrieval plan.

Pipeline position:

    user message + history
        → understand_query()  (domain, status, currency, rewritten query)
        → retrieve(rewritten_query)
        → generate(original question, evidence, history)

No LLM call here — deterministic rewrite keeps latency low and Hit@K stable.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

_TOKEN = re.compile(r"[a-z0-9]+|₹|€|\$")

# Colloquial → policy vocabulary used in seeded chunks.
_SYNONYMS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\brupees?\b|₹|inr\b", re.I), "INR rupee"),
    (re.compile(r"\bdollars?\b|\$|usd\b", re.I), "USD dollar"),
    (re.compile(r"\beuros?\b|€|eur\b", re.I), "EUR euro"),
    (re.compile(r"\brefunds?\b|\breversals?\b|\breverse\b", re.I), "refund recovery cancellation"),
    (re.compile(r"\bget\s+(?:my|the)\s+money\s+back\b", re.I), "refund recovery"),
    (re.compile(r"\b(?:done|completed|already\s+sent|gone through)\b", re.I), "settled settlement"),
    (re.compile(r"\bpending\b|\bnot\s+yet\s+sent\b", re.I), "Pending"),
    (re.compile(r"\bcancel(?:led|lation)?\b|\bstop\s+(?:the\s+)?payment\b", re.I), "cancellation cancel"),
    (re.compile(r"\bfraud\b|\bunauthori[sz]ed\b|\bscam\b", re.I), "fraud unauthorised"),
    (re.compile(r"\bdomestic\b|\blocal\b|\bwithin\s+(?:india|the\s+country)\b", re.I), "domestic"),
    (re.compile(r"\binternational\b|\babroad\b|\boverseas\b|\bswift\b|\bwire\b", re.I), "international"),
    (re.compile(r"\bscheduled\b|\blater\b|\bfuture\s+dated\b", re.I), "scheduled"),
    (re.compile(r"\binstant\b|\bimps\b|\bupi\b", re.I), "instant"),
)

_DOMAIN_HINTS: dict[str, tuple[str, ...]] = {
    "fraud": ("fraud", "unauthorised", "unauthorized", "scam"),
    "recovery": ("recover", "recovery"),
    "cancellation": (
        "cancel",
        "cancelled",
        "cancellation",
        "refund",
        "reverse",
        "reversal",
        "money back",
    ),
    "domestic": ("domestic", "scheduled", "instant", "neft", "rtgs", "imps", "sepa"),
}

_STATUS_TERMS = {
    "settled": (
        "settled",
        "settlement",
        "settles",
        "settle",
        "done",
        "completed",
        "already",
    ),
    "pending": ("pending",),
    "scheduled": ("scheduled",),
}

_CURRENCY_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("INR", re.compile(r"\b(?:inr|rupees?)\b|₹", re.I)),
    ("USD", re.compile(r"\b(?:usd|dollars?)\b|\$", re.I)),
    ("EUR", re.compile(r"\b(?:eur|euros?)\b|€", re.I)),
)

_SCOPE_TERMS = (
    "transfer",
    "payment",
    "pay ",
    "cancel",
    "recover",
    "settlement",
    "settled",
    "fraud",
    "unauthorised",
    "unauthorized",
    "domestic",
    "scheduled",
    "instant",
    "international",
    "policy",
    "escalat",
    "bank",
    "wire",
    "remittance",
    "chargeback",
    "refund",
    "dispute",
    "beneficiary",
    "account",
    "compliance",
    "case",
    "notification",
    "customer",
    "transaction",
    "eligibility",
    "rupee",
    "rupees",
    "inr",
    "dollar",
    "dollars",
    "usd",
    "euro",
    "euros",
    "eur",
    "sepa",
    "neft",
    "rtgs",
    "imps",
    "swift",
    "remit",
)

_FOLLOW_UP_CUES = (
    "that",
    "this",
    "it",
    "those",
    "same",
    "also",
    "and ",
    "what about",
    "no ",
    "done",
    "settled",
    "completed",
    "already",
    "pending",
    "actually",
)


@dataclass(frozen=True)
class QueryPlan:
    """Structured view of what the user is asking, for retrieve + generate."""

    original: str
    retrieval_query: str
    domain: str
    status: str | None = None
    currency: str | None = None
    corridor: str | None = None  # international | domestic | None
    in_scope: bool = True
    is_follow_up: bool = False
    prior_user_question: str | None = None
    # Standalone question for generate/retrieve that keeps thread context.
    resolved_question: str = ""
    terms: list[str] = field(default_factory=list)


def classify_domain(
    question: str,
    *,
    chat_history: list[dict[str, str]] | None = None,
) -> str:
    q = (question or "").lower()
    for domain, hints in _DOMAIN_HINTS.items():
        if any(h in q for h in hints):
            return domain
    inherit_cues = (
        "done",
        "settle",
        "pending",
        "complete",
        "already",
        "no ",
        "actually",
        "what about",
        "and ",
        "also",
        "after it",
        "after that",
    )
    if chat_history and any(cue in q for cue in inherit_cues):
        for turn in reversed(chat_history):
            if turn.get("role") != "user":
                continue
            prior = classify_domain(str(turn.get("content") or ""))
            if prior != "general":
                return prior
    return "general"


def detect_status(text: str) -> str | None:
    q = (text or "").lower()
    for status, terms in _STATUS_TERMS.items():
        if any(t in q for t in terms):
            return status
    return None


def detect_currency(text: str) -> str | None:
    for code, pattern in _CURRENCY_PATTERNS:
        if pattern.search(text or ""):
            return code
    return None


def detect_corridor(text: str) -> str | None:
    q = (text or "").lower()
    if any(w in q for w in ("international", "abroad", "overseas", "swift", "wire", "remittance")):
        return "international"
    if any(w in q for w in ("domestic", "local", "neft", "rtgs", "imps", "sepa", "within india")):
        return "domestic"
    return None


def in_policy_scope(
    question: str,
    *,
    chat_history: list[dict[str, str]] | None = None,
) -> bool:
    q = (question or "").strip().lower()
    if not q:
        return False
    if classify_domain(q) != "general":
        return True
    if re.search(r"\bp0?\d{1,2}\b", q):
        return True
    if any(term in q for term in _SCOPE_TERMS):
        return True
    if chat_history and len(q.split()) <= 10:
        for turn in reversed(chat_history):
            if turn.get("role") == "user" and in_policy_scope(str(turn.get("content") or "")):
                return True
    return False


def _last_user_question(chat_history: list[dict[str, str]] | None) -> str | None:
    if not chat_history:
        return None
    for turn in reversed(chat_history):
        if turn.get("role") != "user":
            continue
        content = str(turn.get("content") or "").strip()
        if content:
            return content
    return None


def _last_assistant_answer(chat_history: list[dict[str, str]] | None) -> str | None:
    if not chat_history:
        return None
    for turn in reversed(chat_history):
        if turn.get("role") != "assistant":
            continue
        content = str(turn.get("content") or "").strip()
        if content:
            return content
    return None


def _is_follow_up(text: str, chat_history: list[dict[str, str]] | None) -> bool:
    """Prefer keeping the thread unless the user clearly starts a new topic."""
    if not chat_history:
        return False
    prior = _last_user_question(chat_history)
    if not prior:
        return False
    lowered = text.lower().strip()
    words = text.split()
    if any(cue in lowered for cue in _FOLLOW_UP_CUES) or len(words) <= 18:
        return True
    # Active banking thread: short/medium turns stay in the same case.
    if in_policy_scope(prior):
        prior_domain = classify_domain(prior)
        cur_domain = classify_domain(text)
        if cur_domain in {"general", prior_domain}:
            return True
        if in_policy_scope(text) and len(words) <= 28:
            return True
    return False


def resolve_question(
    original: str,
    *,
    prior: str | None,
    prior_assistant: str | None,
    is_follow_up: bool,
    domain: str,
    status: str | None,
    currency: str | None,
) -> str:
    """Build a self-contained question so generate does not drop thread context."""
    text = (original or "").strip()
    if not is_follow_up or not prior:
        return text
    bits = [
        "This is a continuation of the same customer case.",
        f"Earlier the user asked: {prior}",
    ]
    if prior_assistant:
        bits.append(f"The assistant previously answered: {prior_assistant[:320]}")
    bits.append(f"The user's latest message: {text}")
    corrections: list[str] = []
    if status:
        corrections.append(f"treat transfer status as {status}")
    if currency:
        corrections.append(f"currency is {currency}")
    if domain and domain != "general":
        corrections.append(f"topic is {domain}")
    if corrections:
        bits.append("Apply these corrections: " + "; ".join(corrections) + ".")
    bits.append(
        "Answer the combined intent using the latest corrections; "
        "do not restart as a brand-new unrelated question."
    )
    return " ".join(bits)


def _apply_synonyms(text: str) -> str:
    pieces = [text]
    for pattern, replacement in _SYNONYMS:
        if pattern.search(text):
            pieces.append(replacement)
    return " ".join(pieces)


def _domain_policy_terms(domain: str) -> str:
    return {
        "cancellation": "international transfer cancellation Pending settlement P01 P02",
        "recovery": "recovery request after settlement eligibility P03",
        "fraud": "fraud escalation unauthorised payment P05",
        "domestic": "domestic scheduled instant transfer cancellation P04",
        "general": "bank policy transfer payment",
    }.get(domain, "bank policy")


def rewrite_for_retrieval(
    question: str,
    *,
    domain: str,
    status: str | None,
    currency: str | None,
    corridor: str | None,
    prior: str | None,
    is_follow_up: bool,
) -> str:
    """Build a dense, policy-vocabulary query string for lexical + vector retrieve."""
    parts: list[str] = []
    if is_follow_up and prior:
        parts.append(_apply_synonyms(prior))
    parts.append(_apply_synonyms(question))
    parts.append(_domain_policy_terms(domain))
    if status == "settled":
        parts.append("settled settlement completed cancellation closed recovery")
    elif status == "pending":
        parts.append("Pending cancellation allowed international")
    elif status == "scheduled":
        parts.append("scheduled domestic cancellation before execution")
    if currency:
        parts.append(currency)
        if currency == "INR":
            parts.append("INR rupee NEFT RTGS IMPS")
        elif currency == "USD":
            parts.append("USD dollar wire")
        elif currency == "EUR":
            parts.append("EUR euro SEPA")
    if corridor:
        parts.append(corridor)
    # Deduplicate tokens while preserving order.
    seen: set[str] = set()
    ordered: list[str] = []
    for tok in _TOKEN.findall(" ".join(parts).lower()):
        if tok in seen or len(tok) < 2:
            continue
        seen.add(tok)
        ordered.append(tok)
    return " ".join(ordered)


def understand_query(
    question: str,
    chat_history: list[dict[str, str]] | None = None,
) -> QueryPlan:
    """Parse a user turn into a QueryPlan used by retrieve + generate."""
    original = (question or "").strip()
    prior = _last_user_question(chat_history)
    prior_assistant = _last_assistant_answer(chat_history)
    follow = _is_follow_up(original, chat_history)
    # Merge prior + current for signal detection on short corrections.
    signal_text = f"{prior or ''} {original}".strip() if follow and prior else original

    domain = classify_domain(original, chat_history=chat_history)
    status = detect_status(signal_text) or detect_status(original)
    currency = detect_currency(signal_text) or detect_currency(original)
    corridor = detect_corridor(signal_text) or detect_corridor(original)
    # Follow-ups inherit scope from the active banking thread.
    scope = in_policy_scope(original, chat_history=chat_history) or (
        bool(follow and prior and in_policy_scope(prior))
    )

    retrieval_query = rewrite_for_retrieval(
        original,
        domain=domain,
        status=status,
        currency=currency,
        corridor=corridor,
        prior=prior if follow else None,
        is_follow_up=follow,
    )
    resolved = resolve_question(
        original,
        prior=prior,
        prior_assistant=prior_assistant,
        is_follow_up=follow,
        domain=domain,
        status=status,
        currency=currency,
    )
    terms = retrieval_query.split()

    return QueryPlan(
        original=original,
        retrieval_query=retrieval_query or original,
        domain=domain,
        status=status,
        currency=currency,
        corridor=corridor,
        in_scope=scope,
        is_follow_up=follow,
        prior_user_question=prior if follow else None,
        resolved_question=resolved,
        terms=terms,
    )
