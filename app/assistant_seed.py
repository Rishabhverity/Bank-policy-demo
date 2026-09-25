"""Deterministic assistant demo data for rag and agent modes (no live LLM)."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class EvidenceChunk:
    policy_id: str
    chunk_id: str
    rank: int
    body: str
    cited: bool = True


@dataclass(frozen=True)
class ChatMessage:
    role: str  # user | assistant
    text: str
    citations: tuple[str, ...] = ()


@dataclass(frozen=True)
class ConversationDemo:
    conversation_id: str
    run_id: str
    question: str
    answer: str
    confidence: str
    escalation: str
    validation: str
    evidence: tuple[EvidenceChunk, ...]
    prompt: str
    model: str
    sampling: str
    prompt_tokens: str


@dataclass(frozen=True)
class AgentStep:
    step: int
    tool: str
    kind: str  # read | write
    arguments: str
    observation: str
    observation_tone: str  # ok | wait | muted


@dataclass(frozen=True)
class AgentRunDemo:
    run_id: str
    title: str
    goal: str
    status_label: str
    plan: str
    steps: tuple[AgentStep, ...]
    approve_step: int
    approve_summary: str
    limits_note: str


@dataclass(frozen=True)
class SpanRow:
    stage: str
    component: str
    duration: str
    recorded: str


@dataclass(frozen=True)
class RunRecordDemo:
    run_id: str
    correlation_id: str
    meta_line: str
    validator: str
    total_time: str
    tokens: str
    prompt_version: str
    spans: tuple[SpanRow, ...]


CNV_0042 = ConversationDemo(
    conversation_id="CNV-0042",
    run_id="RUN-000311",
    question=(
        "A customer sent €5,000 internationally yesterday. "
        "The transaction shows settled. Can it still be cancelled?"
    ),
    answer=(
        "A settled international transfer cannot normally be cancelled through the "
        "standard process [P02]. The case may be handled with a post-settlement "
        "recovery request, which is not guaranteed [P03]."
    ),
    confidence="Confidence high",
    escalation="No escalation needed",
    validation="Validated: schema, marker, citations",
    evidence=(
        EvidenceChunk(
            "P02",
            "P02-v2.0-01",
            1,
            "After final settlement, an international transfer cannot be cancelled "
            "through the standard cancellation process.",
        ),
        EvidenceChunk(
            "P03",
            "P03-v1.2-01",
            2,
            "After settlement, a recovery request may be raised. Recovery is not guaranteed.",
        ),
        EvidenceChunk(
            "P04",
            "P04-v2.2-01",
            3,
            "Domestic scheduled transfers may be cancelled before execution.",
            cited=False,
        ),
    ),
    prompt="BPC-SYS-002 v2.3",
    model="pinned-chat-a",
    sampling="t 0.2 · top-p 0.9",
    prompt_tokens="3,412 of 102,400",
)

RUN_000312 = AgentRunDemo(
    run_id="RUN-000312",
    title="Resolve a settled transfer",
    goal=(
        "Goal from Asha Rao: the customer wants the €5,000 sent yesterday back. "
        "Raise recovery if eligible and tell the customer."
    ),
    status_label="AI agent · step 4 of 5 · paused",
    plan=(
        "1 find the transfer → 2 read the recovery policy → 3 check eligibility → "
        "4 raise a recovery request only if eligible → 5 send template NT-02. "
        "Stop if any read fails or eligibility is negative."
    ),
    steps=(
        AgentStep(
            1,
            "search_transactions",
            "read",
            "customer CUS-0017, amount 5000 EUR, date 30 Sep",
            "1 match · TRF-000101 · Settled",
            "ok",
        ),
        AgentStep(
            2,
            "get_policy",
            "read",
            "P03",
            "P03 v1.2 · approved",
            "ok",
        ),
        AgentStep(
            3,
            "check_recovery_eligibility",
            "read",
            "TRF-000101",
            "eligible · ELC-000059",
            "ok",
        ),
        AgentStep(
            4,
            "raise_recovery_request",
            "write",
            "TRF-000101, ELC-000059",
            "waiting for your approval",
            "wait",
        ),
        AgentStep(
            5,
            "send_notification",
            "write",
            "NT-02 to CUS-0017",
            "not started",
            "muted",
        ),
    ),
    approve_step=4,
    approve_summary=(
        "raise_recovery_request on TRF-000101 using eligible check ELC-000059, "
        "made 1 minute ago. The precondition step 3 ran first and succeeded."
    ),
    limits_note=(
        "Limits: 8 steps · 60 seconds · 20,000 tokens. Stop reason is recorded with "
        "the run. Available in agent mode only; never loaded in rag or conventional mode."
    ),
)

RUN_000311 = RunRecordDemo(
    run_id="RUN-000311",
    correlation_id="7f3a9c2e",
    meta_line="Correlation id 7f3a9c2e · retained in full · training defects active: none",
    validator="Passed",
    total_time="1.35 s",
    tokens="3,412 / 96",
    prompt_version="BPC-SYS-002 v2.3",
    spans=(
        SpanRow("request", "conversation.service", "2 ms", "principal USR-001 · scope Retail/EU"),
        SpanRow("classify", "query.processor", "14 ms", "domain: transfers · cancellation"),
        SpanRow(
            "retrieve",
            "retriever.reranker",
            "41 ms",
            "P02-v2.0-01, P03-v1.2-01, P04-v2.2-01 · k 5",
        ),
        SpanRow("assemble", "prompt.builder", "3 ms", "S C H R Q O · hash 9c1e...a47"),
        SpanRow("budget", "prompt.guard", "6 ms", "3,412 tokens · no reduction"),
        SpanRow("invoke", "llm.gateway", "1,284 ms", "pinned-chat-a · t 0.2 · finish stop"),
        SpanRow(
            "validate",
            "response.validator",
            "2 ms",
            "schema ok · marker REQ_POLICY_01 · citations ⊆ supplied",
        ),
    ),
)

ASSISTANT_MODES = frozenset({"rag", "agent", "multi_agent"})
AGENT_MODES = frozenset({"agent", "multi_agent"})

MISSING_EVIDENCE = "Insufficient approved policy evidence."


def conversation_for(conversation_id: str = "CNV-0042") -> ConversationDemo | None:
    if conversation_id.upper() in {"CNV-0042", "CNV0042"}:
        return CNV_0042
    return CNV_0042


def agent_run_for(run_id: str) -> AgentRunDemo | None:
    if run_id.upper() == "RUN-000312":
        return RUN_000312
    return None


def run_record_for(run_id: str) -> RunRecordDemo | None:
    if run_id.upper() == "RUN-000311":
        return RUN_000311
    if run_id.upper() == "RUN-000312":
        # Agent runs still have a thin record page when opened from history.
        return None
    return None
