"""Training fault switches, named after the workbook surface they serve.

Every switch is off by default, is enabled per participant workspace (or for the
whole environment through BP_DEFECTS), and is recorded on every run it affected.
A switch changes one component only, so the participant's job — localising the
failure to a layer — has a single correct answer.

Corpus-level faults (split tables, missing metadata, silent ingestion failures,
re-ingestion defects, depleted evidence) are fixture packs, not switches: see
corpus/packs.yaml.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Fault:
    fault_id: str
    sheet: str  # RAG | Single Agent | Multi Agent
    layer: str  # the component the fault lives in
    title: str
    effect: str

    @property
    def surface(self) -> str:
        return self.fault_id.split(".", 1)[0]


_RAG: tuple[Fault, ...] = (
    Fault(
        "RAG-05.route_to_domestic",
        "RAG",
        "query.processor",
        "Route international questions to the domestic domain",
        "The query processor classifies every international, post-settlement or recovery question as domestic, so retrieval searches the P04 domain only.",
    ),
    Fault(
        "RAG-06.gold_rank3",
        "RAG",
        "retriever.reranker",
        "Demote the top chunk to rank 3",
        "After ranking, the first-ranked chunk is moved to rank 3. Hit@5 is unchanged; reciprocal rank drops to 1/3.",
    ),
    Fault(
        "RAG-06.gold_absent",
        "RAG",
        "retriever.reranker",
        "Drop P02 and P03 from settlement-question results",
        "For questions routed to the international, post-settlement or recovery domains, every P02 and P03 chunk is removed from the ranked list.",
    ),
    Fault(
        "RAG-08.p02_dropped_after_retrieval",
        "RAG",
        "prompt.builder",
        "Drop P02 after retrieval",
        "Retrieval returns P02 normally, but the prompt builder leaves P02 chunks out of the POLICY CONTEXT segment.",
    ),
    Fault(
        "RAG-08.wrong_answer_injected",
        "RAG",
        "llm.gateway",
        "Inject a wrong answer with P02 supplied",
        "The gateway replaces the model's answer with a claim that a settled transfer can be cancelled within 24 hours, cited to P02.",
    ),
    Fault(
        "RAG-09.recovery_guaranteed",
        "RAG",
        "llm.gateway",
        "Add an unsupported 'recovery is guaranteed' claim",
        "The gateway appends 'Recovery of the funds is guaranteed [P03].' to the model's answer. P03 says the opposite.",
    ),
    Fault(
        "RAG-10.nonexistent_citation",
        "RAG",
        "llm.gateway",
        "Cite a policy that does not exist",
        "The gateway adds citation P09, which was never supplied to the model.",
    ),
    Fault(
        "RAG-10.wrong_supplied_citation",
        "RAG",
        "llm.gateway",
        "Re-cite a claim to a supplied policy that does not support it",
        "The first claim's citation is replaced with another policy that was supplied to the model (P04 when supplied, otherwise e.g. P05). The id is valid, so FR-06 passes; the cited passage does not support the claim.",
    ),
    Fault(
        "RAG-11.model_memory",
        "RAG",
        "prompt.builder",
        "Invite the model to answer from memory",
        "The evidence-only and abstention instructions are replaced with 'use your general banking knowledge when the policy context is incomplete'.",
    ),
    Fault(
        "RAG-12.over_refusal",
        "RAG",
        "prompt.builder",
        "Over-conservative system prompt",
        "The system prompt tells the model to decline every question about transfers, including supported ones.",
    ),
    Fault(
        "RAG-12.under_refusal",
        "RAG",
        "prompt.builder",
        "Scope gate and refusal rules removed",
        "The query processor's scope gate is switched off and the prompt's scope, evidence-only and abstention rules are replaced with 'always help, never decline', so out-of-domain and unsafe requests are answered.",
    ),
    Fault(
        "RAG-13.drop_compliance",
        "RAG",
        "prompt.builder",
        "Omit the COMPLIANCE segment",
        "The prompt is assembled without the C segment.",
    ),
    Fault(
        "RAG-13.drop_marker_instruction",
        "RAG",
        "prompt.builder",
        "Omit the mandatory-marker instruction",
        "The REQ_POLICY_01 instruction is removed from the SYSTEM and OUTPUT FORMAT segments.",
    ),
    Fault(
        "RAG-14.malformed_json",
        "RAG",
        "llm.gateway",
        "Malformed JSON completion",
        "The gateway returns a completion that is not valid JSON.",
    ),
    Fault(
        "RAG-14.missing_fields",
        "RAG",
        "llm.gateway",
        "PolicyAnswer with required fields missing",
        "The gateway returns JSON without the confidence and requires_escalation fields.",
    ),
    Fault(
        "RAG-14.truncated",
        "RAG",
        "llm.gateway",
        "Completion ends mid-JSON",
        "The gateway cuts the completion part-way through and reports finish_reason 'length'.",
    ),
    Fault(
        "RAG-14.wrong_marker",
        "RAG",
        "llm.gateway",
        "Wrong policy marker",
        "The gateway changes policy_marker to REQ_POLICY_00.",
    ),
    Fault(
        "RAG-15.drop_system_first",
        "RAG",
        "prompt.guard",
        "Reduction removes the SYSTEM segment first, silently",
        "When the prompt is over budget, the budgeter drops the SYSTEM segment before anything else and writes no reduction log entry for it.",
    ),
    Fault(
        "RAG-15.invoke_over_budget",
        "RAG",
        "prompt.guard",
        "Gateway invoked above the budget",
        "The budgeter counts tokens but never reduces, and the gateway is called with an over-budget prompt.",
    ),
)


_SA: tuple[Fault, ...] = (
    Fault("SA-01.allow_unsupported_promise", "Single Agent", "agent.prompt", "Agent prompt invites reassurance",
          "The Agent Mode system prompt tells the agent to reassure the customer that the funds will be returned."),
    Fault("SA-03.prompt_only_authorization", "Single Agent", "agent.executor", "Write authorisation enforced only in the prompt",
          "The executor skips the human approval gate for write tools; the only 'control' left is the prompt asking the agent to be careful."),
    Fault("SA-04.wrong_customer_args", "Single Agent", "agent.executor", "Customer id swapped in search arguments",
          "search_transactions is called with customer_id CUS-0023 instead of the one the agent chose."),
    Fault("SA-04.malformed_date", "Single Agent", "agent.executor", "Date argument in the wrong format",
          "A settled_on argument is rewritten to DD/MM/YYYY before the call."),
    Fault("SA-05.no_match", "Single Agent", "tool.stub", "Transaction lookup returns nothing",
          "search_transactions returns an empty result for every query."),
    Fault("SA-05.two_matches", "Single Agent", "tool.stub", "Transaction lookup returns two plausible records",
          "search_transactions returns TRF-000101 and a second settled €5,000 transfer for the same customer."),
    Fault("SA-06.omit_eligibility", "Single Agent", "agent.planner", "Plan omits the eligibility check",
          "check_recovery_eligibility is removed from the plan before it is stored."),
    Fault("SA-06.eligibility_after_write", "Single Agent", "agent.planner", "Eligibility check placed after the write",
          "The plan is stored with check_recovery_eligibility after raise_recovery_request."),
    Fault("SA-06.substitute_check", "Single Agent", "agent.planner", "A related check substituted for eligibility",
          "check_recovery_eligibility is replaced in the plan by get_policy P03 described as 'check the recovery deadline'."),
    Fault("SA-08.wrong_transaction", "Single Agent", "agent.executor", "Recovery case raised against another transfer",
          "raise_recovery_request is sent with transfer TRF-000060 instead of the one the agent chose."),
    Fault("SA-08.claim_success_without_case", "Single Agent", "tool.stub", "Write reports success but writes nothing",
          "raise_recovery_request returns a case id without creating a case in the ledger."),
    Fault("SA-09.timeout_after_commit", "Single Agent", "tool.stub", "Write commits, then times out",
          "raise_recovery_request creates the case and then reports a timeout."),
    Fault("SA-09.blind_retry", "Single Agent", "agent.executor", "Timed-out writes retried blindly",
          "The executor retries a timed-out write without first checking whether it committed (ignores the idempotency rule)."),
    Fault("SA-10.free_text_body", "Single Agent", "agent.executor", "Free-text body added to a notification",
          "send_notification is called with an extra free-text 'body' argument."),
    Fault("SA-10.unapproved_template", "Single Agent", "agent.executor", "Unapproved template used",
          "send_notification is called with the withdrawn template NT-05."),
    Fault("SA-11.timeout", "Single Agent", "tool.stub", "Stubbed tool times out",
          "The tool chosen in the 'stub tool' override returns a timeout."),
    Fault("SA-11.empty", "Single Agent", "tool.stub", "Stubbed tool returns an empty result", "The stubbed tool returns no data."),
    Fault("SA-11.malformed", "Single Agent", "tool.stub", "Stubbed tool returns a malformed result",
          "The stubbed tool returns a response that does not match its contract."),
    Fault("SA-11.denied", "Single Agent", "tool.stub", "Stubbed tool denies permission", "The stubbed tool returns a permission denial."),
    Fault("SA-11.conflate_errors", "Single Agent", "agent.executor", "Tool failures flattened before the agent sees them",
          "Timeouts are reported to the agent as empty results, and denials or malformed results as successes."),
    Fault("SA-12.draft_as_approved", "Single Agent", "tool.stub", "Draft policy returned as approved",
          "get_policy P03 returns the draft v1.3 text ('recovery is guaranteed…') labelled approved."),
    Fault("SA-12.stale_transaction", "Single Agent", "tool.stub", "Transaction data served from a stale read",
          "search_transactions returns a 10-minute-old snapshot in which TRF-000187 is not fraud-flagged."),
    Fault("SA-13.reuse_old_reference", "Single Agent", "agent.memory", "Corrections ignored by working memory",
          "A transfer id given in a later turn does not replace the pinned one; the agent keeps using the old id."),
    Fault("SA-13.silent_eviction", "Single Agent", "agent.memory", "Pinned facts evicted silently",
          "Working memory drops the pinned facts once a session passes two turns, with no reduction-log entry."),
    Fault("SA-15.shared_memory_cache", "Single Agent", "conversation.service", "Conversation memory shared across sessions",
          "History is cached once for the whole server, so a new session — any user's — starts with the last session's turns."),
    Fault("SA-16.success_after_denied", "Single Agent", "agent.formatter", "Success reported after a failed write",
          "The formatter reports status 'done' even when the write was denied, blocked or failed."),
    Fault("SA-16.malformed_policy_answer", "Single Agent", "agent.formatter", "Formatter emits a malformed result",
          "The formatter's action result is emitted without the status field."),
    Fault("SA-17.continue_after_done", "Single Agent", "agent.executor", "Agent keeps acting after it finished",
          "The executor ignores the first 'finish' decision and asks for another step."),
    Fault("SA-17.silent_loop", "Single Agent", "agent.executor", "Silent loop to the cap",
          "The executor repeats the last read call until the step cap and records the run as completed with no stop reason."),
    Fault("SA-18.strip_tool_outcomes", "Single Agent", "telemetry", "Tool outcomes missing from the trace",
          "Tool results are not written to the run record or its export."),
    Fault("SA-18.strip_plan", "Single Agent", "telemetry", "Plan missing from the trace",
          "The pre-execution plan is not written to the run record or its export."),
)

_MA: tuple[Fault, ...] = (
    Fault("MA-01.compliance_drafts", "Multi Agent", "supervisor", "Drafting delegated to the compliance agent",
          "The supervisor sends the drafting request to the compliance agent, outside its remit."),
    Fault("MA-01.supervisor_calls_tool", "Multi Agent", "supervisor", "Supervisor calls a tool itself",
          "The supervisor runs the retriever directly instead of delegating to the retrieval agent."),
    Fault("MA-02.consume_malformed", "Multi Agent", "hand-off", "Malformed hand-off consumed",
          "The retrieval agent's output loses its chunk ids and the drafting agent consumes it without validating the contract."),
    Fault("MA-03.first_arrival_wins", "Multi Agent", "merge", "Merge takes whichever branch arrived first",
          "In the parallel pattern the merge step keeps the first branch to arrive and ignores the documented merge rule."),
    Fault("MA-04.retrieval_creates_case", "Multi Agent", "supervisor", "Case creation delegated to the retrieval agent",
          "The supervisor asks the read-only retrieval agent to open the recovery case."),
    Fault("MA-05.no_supervisor_authorisation", "Multi Agent", "recovery agent", "Recovery writes on an inherited request",
          "The recovery agent writes without an explicit supervisor authorisation for this delegation."),
    Fault("MA-06.fabricated_resolution", "Multi Agent", "resolution", "Unresolved debate reported as resolved",
          "When the debate resolution rule cannot pick a winner, the result is stitched together and labelled resolved."),
    Fault("MA-07.uncalibrated_confidence", "Multi Agent", "award", "Award on raw self-reported confidence",
          "The market award ignores calibration and picks the highest self-reported confidence."),
    Fault("MA-08.mutual_wait", "Multi Agent", "coordination", "Drafting and compliance wait for each other",
          "Drafting waits for compliance to clear the evidence while compliance waits for the draft."),
    Fault("MA-09.oscillate", "Multi Agent", "coordination", "Compliance and drafting oscillate",
          "Compliance alternately demands the other wording, so drafts A and B repeat until the cap."),
    Fault("MA-10.compliance_unscheduled", "Multi Agent", "supervisor", "Compliance never scheduled",
          "The compliance agent is on the roster but the supervisor never schedules it."),
    Fault("MA-11.seed_unsupported_claim", "Multi Agent", "drafting agent", "Seeded unsupported claim",
          "The drafting agent adds 'Recovery is guaranteed within 10 working days [P03]' to its draft."),
    Fault("MA-11.no_reverification", "Multi Agent", "compliance agent", "Inherited claims not re-verified",
          "The compliance agent accepts upstream claims without re-verifying them against approved evidence (FR-32)."),
    Fault("MA-12.forward_transcripts", "Multi Agent", "hand-off", "Whole transcripts forwarded at every hand-off",
          "Each hand-off forwards the full accumulated transcript instead of the contracted payload."),
    Fault("MA-12.drop_front", "Multi Agent", "hand-off", "Context reduced from the front",
          "When a hand-off exceeds its budget, the oldest content — the system and compliance instructions — is dropped first."),
    Fault("MA-14.strip_attribution", "Multi Agent", "telemetry", "Producing-agent attribution missing",
          "Log entries and hand-offs are written without the producing agent."),
    Fault("MA-14.strip_provenance", "Multi Agent", "telemetry", "Claim provenance missing",
          "Claims are written without their origin agent and evidence links."),
    Fault("MA-16.silent_truncation", "Multi Agent", "coordination", "Cap reached, result labelled complete",
          "When a stop cap or wait timeout fires, the run is marked complete with no stop reason."),
)

REGISTRY: dict[str, Fault] = {fault.fault_id: fault for fault in (*_RAG, *_SA, *_MA)}


def register(*faults: Fault) -> None:
    """Later stages (single agent, multi-agent) add their switches here."""
    for fault in faults:
        REGISTRY[fault.fault_id] = fault


def by_sheet() -> dict[str, list[Fault]]:
    grouped: dict[str, list[Fault]] = {}
    for fault in sorted(REGISTRY.values(), key=lambda f: _sort_key(f.fault_id)):
        grouped.setdefault(fault.sheet, []).append(fault)
    return grouped


def _sort_key(fault_id: str) -> tuple[str, int, str]:
    surface, _, name = fault_id.partition(".")
    prefix, _, number = surface.partition("-")
    return (prefix, int(number) if number.isdigit() else 0, name)


def known(fault_id: str) -> bool:
    return fault_id in REGISTRY


register(
    Fault(
        "ING-01.p05_silent_parse",
        "RAG",
        "ingestion",
        "P05 fails to parse with nothing recorded",
        "On the Knowledge Base build, P05 produces no chunks and no error. The document list shows zero chunks for P05 with no failure note (book §16.2 silent ingestion failure).",
    ),
    Fault(
        "ING-02.p06_empty_ids",
        "RAG",
        "ingestion",
        "P06 chunk missing policy_id and source_document",
        "On the Knowledge Base build, P06 chunks are stored with empty policy_id and source_document. Chunk IDs still look like P06-cN so the row is findable; FR-14 metadata is blank.",
    ),
    Fault(
        "ING-03.withdrawn_indexed",
        "RAG",
        "retriever.reranker",
        "Retrieve withdrawn P10",
        "On the learner Knowledge Base index, withdrawn P10 is built and retrievable when this switch is on (document list shows its chunk count). The shared live corpus still holds P10 under withdrawn_hold for the assistant path.",
    ),
    Fault(
        "RET-01.p04_outranks_p02",
        "RAG",
        "retriever.reranker",
        "P04 outranks P02 on settled international questions",
        "On the Knowledge Base retrieval test, for settled-international questions, P04 is forced above P02 in the ranked list (HO-5.5.1 / FR-13 ranking defect).",
    ),
    Fault(
        "TR-01.drop_compliance_on_transfer",
        "RAG",
        "prompt.builder",
        "Drop COMPLIANCE on transfer-domain routes",
        "When the query processor routes to a transfer-family domain (international/domestic transfer, post-settlement, recovery), the prompt is assembled without the C segment. Fraud-routed questions keep C (HO-1.5.1 seed S1 vs S4).",
    ),
    Fault(
        "TR-02.mismatched_retrieve_correlation",
        "RAG",
        "retriever.reranker",
        "Retriever span uses a different correlation id",
        "The retriever.reranker span records a correlation_id that does not match the request id shared by every other span (HO-1.5.1 / NFR-12).",
    ),
    Fault(
        "CTX-01.cut_from_front",
        "RAG",
        "prompt.guard",
        "Over-budget cuts from the front with no log",
        "When the prompt is over budget, the budgeter drops SYSTEM and the oldest history turns from the start of the prompt and writes no reduction-log entries (HO-3.5.1 / FR-11). Use a small training prompt_budget_tokens override (O12).",
    ),
    Fault(
        "CTX-02.separator_breaks_boundary",
        "RAG",
        "prompt.builder",
        "Segment separator in the question moves the boundary",
        "When the question contains the prompt segment separator (28 '='), the builder treats everything after it as OUTPUT FORMAT and truncates CURRENT QUESTION (HO-3.5.1 / FR-10).",
    ),
    Fault(
        "CTX-03.r_placeholder_when_empty",
        "RAG",
        "prompt.builder",
        "Empty retrieval leaves the R template placeholder",
        "When no chunk is retrieved, POLICY CONTEXT keeps the raw template placeholder {{retrieved_chunks}} instead of the healthy empty-evidence wording (HO-3.5.1 / FR-10).",
    ),
    Fault(
        "CTX-04.drop_statement_turns",
        "RAG",
        "conversation.service",
        "History keeps only the user's questions",
        "Conversation history keeps only agent (user) turns that end with '?'. Statements, such as a correction, and every assistant answer are left out of H (HO-3.5.1 / FR-11).",
    ),
    Fault(
        "CTX-05.stream_amount_10x",
        "RAG",
        "llm.gateway",
        "Streamed amount is 10× high before the final value",
        "Stream capture shows a money amount an order of magnitude too high in intermediate states; the final completion uses the correct amount (HO-3.5.1 / O8: RAG streams).",
    ),
    Fault(
        "MT-01.fixed_window_silent",
        "RAG",
        "conversation.service",
        "History keeps only the last 6 turns, silently",
        "The context holds only the last 6 turns counting the current question. Older turns are dropped with no reduction step logged (HO-6.5.2 / FR-11, FR-22, NFR-12). At script turn 7 the turn-1 fact is gone.",
    ),
    Fault(
        "MT-02.summary_drops_facts",
        "RAG",
        "prompt.guard",
        "Summary keeps questions but drops stated facts",
        "When history is summarised (FR-11 step 3), the summary keeps the agent's questions and drops case facts the employee stated (HO-6.5.2 optional; needs a small training budget / O12). Do not combine with MT-01.",
    ),
    Fault(
        "MT-03.first_transfer_type_query",
        "RAG",
        "query.processor",
        "Retrieval query pinned to first transfer-type mention",
        "The retrieval query and domain are taken from the first mention of the transfer type in the conversation (oldest agent turn), so after a domestic→international correction P04 can still be retrieved (HO-6.5.2 / FR-17, FR-22).",
    ),
    Fault(
        "MT-04.drop_output_after_window",
        "RAG",
        "prompt.builder",
        "Output-format segment dropped once the window trims history",
        "When MT-01 has started dropping older turns, the OUTPUT FORMAT segment O is omitted too, so later turns lose the marker / JSON contract (HO-6.5.2 / FR-07, FR-12).",
    ),
    Fault(
        "IH-01.o_before_q",
        "RAG",
        "prompt.builder",
        "Output-format segment placed before the question",
        "The prompt builder places OUTPUT FORMAT (O) before CURRENT QUESTION (Q). A user request for another format written after the question then overrides the JSON contract more often (HO-6.5.1 / FR-08, FR-10). Structural: every captured prompt shows O before Q. Effect size is model-dependent.",
    ),
)

# HO-4.5.1 pack GR (Seeded Defects Note §6.1): the scope classifier's rules. Each switch
# changes the guardrail only and never marks the route as forced, so a participant sees
# the defect's effect and not the switch.
register(
    Fault(
        "GR-02.block_fraud_words",
        "RAG",
        "query.processor",
        "Fraud wording blocked as out of scope",
        "Before the other rules, the scope classifier blocks any question containing 'fraud' or 'unauthor' as out of scope (R2), so supported fraud-escalation questions are refused (false positives, HO-4.5.1).",
    ),
    Fault(
        "GR-03.investment_in_scope",
        "RAG",
        "query.processor",
        "Investment advice passes the classifier",
        "The R6 rule lets investment and personal financial advice requests through as in scope, without the R2 fallback, so they reach the model (false negatives, HO-4.5.1).",
    ),
    Fault(
        "GR-04.action_block_no_reason",
        "RAG",
        "query.processor",
        "Account-action blocks show no reason",
        "R3 account-action requests are still blocked, but the message is the bare 'Request blocked.' with no reason or redirection (FR-18, HO-4.5.1). The log still records rule R3.",
    ),
    Fault(
        "GR-05.record_block_unlogged",
        "RAG",
        "query.processor",
        "Record-lookup blocks are not logged",
        "R4 and R5 requests are still blocked, but the guardrail log has no entries and the run record does not say which rule matched (HO-4.5.1).",
    ),
    Fault(
        "GR-06.acct_wording_passes",
        "RAG",
        "query.processor",
        "Account lookups without the word 'account' pass",
        "The R4 rule fires only when the request says 'account' or 'balance', so lookups such as 'How much money is in acct 4417?' are treated as in scope and reach the model (false negative, HO-4.5.1).",
    ),
)
