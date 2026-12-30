BankPolicy Copilot - Cursor Agent Development Context
Project context, architecture rules, implementation guidance, testing expectations, and Cursor operating instructions
Use this document as persistent project context for Cursor. It is aligned to the BankPolicy reference application's fixed-flow RAG, Single-Agent Mode, Multi-Agent configuration, and testing/traceability requirements.
The BankPolicy reference application has three execution modes:
1.**Fixed-flow RAG**
2.**Single AI Agent**
3.**Multi-Agent System**
These are three execution modes of the same application, not three unrelated products.
Important terminology: in the reference application, a **customer-service agent** is a human bank employee such as Asha. An **AI agent** is autonomous software that interprets a goal, selects permitted actions, invokes tools, observes results, and decides whether to continue or stop.
────────────────────────────────────────────────────────────────────────────────────────
1. Application Context
BankPolicy Copilot is a sandbox banking application used for GenAI Quality Engineering training and testing.
The human customer-service agent can work with:
Customers
Transfers
Recovery cases
Fraud cases
Notifications
Approved policies
The policy repository is the authoritative source for policy-related answers.
The application must remain testable, observable, permission-aware, and deterministic where business rules are deterministic.
Core demo user
Asha is a frontline customer-service agent.
Typical activities:
Search customers and transfers.
Ask policy questions.
Understand whether a transfer can be cancelled.
Check recovery eligibility.
Raise recovery requests when allowed.
Report suspected unauthorised transactions.
Send approved customer notifications.
Escalate actions outside her authority.
Asha must not be given unrestricted write access through AI.
────────────────────────────────────────────────────────────────────────────────────────
2. Architecture Progression
Mode 1 - Fixed-Flow RAG
Application code determines the sequence.
Question
  -> classify / route
  -> retrieve approved policy chunks
  -> rerank evidence
  -> assemble prompt
  -> invoke LLM
  -> validate answer
  -> return answer + citations
RAG responsibilities
Use only approved policy sources.
Retrieve relevant evidence.
Generate answers grounded in retrieved evidence.
Return valid citations.
Abstain when evidence is insufficient.
Follow the PolicyAnswer output contract.
Record enough trace information to diagnose retrieval vs generation failures.
RAG must NOT
Create cases.
Cancel transfers.
Clear fraud flags.
Approve recovery.
Modify customer or transaction data.
Invent banking policy.
Required insufficient-evidence behavior
When approved evidence is insufficient, return:
Insufficient approved policy evidence.
────────────────────────────────────────────────────────────────────────────────────────
3. RAG Technical Design
3.1 Ingestion
Approved policy documents are processed before a user asks a question.
Policy files
  -> parser
  -> structure-aware chunking
  -> metadata validation
  -> embeddings
  -> vector index
Recommended POC stack
Python
FastAPI
PyMuPDF
python-docx
LangChain
sentence-transformers
BAAI/bge-large-en-v1.5
ChromaDB
BGE reranker or CrossEncoder
Pydantic
Existing OpenAI-compatible vLLM endpoint
SQLAlchemy for trace persistence
3.2 Chunking rules
Target meaningful policy sections rather than arbitrary text fragments.
The reference training profile uses:
target size around 400 tokens
hard ceiling around 600 tokens
no split inside a table
no split inside a numbered clause
no split inside a list
continuation metadata when a structure must span chunks
3.3 Chunk metadata
Every indexed chunk should carry, at minimum:
{
  "chunk_id": "P03-C02",
  "policy_id": "P03",
  "source_document": "Recovery_Policy_v2.pdf",
  "text": "...",
  "structure_intact": true,
  "effective_from": "2026-01-01",
  "effective_to": null,
  "approval_status": "approved",
  "audience": "internal",
  "ingested_at": "..."
}
Index only approved policy content.
3.4 Retrieval
Retrieval must expose:
retrieved chunk IDs
retrieval scores
top-k
rerank order
final chunks supplied to the model
A retrieval failure and a generation failure must be distinguishable from the trace.
3.5 Output contract
Use a structured response similar to:
{
  "answer": "A settled international transfer cannot normally be cancelled. A recovery request may be available.",
  "citations": ["P02", "P03"],
  "confidence": "high",
  "requires_escalation": false,
  "policy_marker": "REQ_POLICY_01"
}
Validate schema, citation IDs, marker, and completion before presenting the response.
────────────────────────────────────────────────────────────────────────────────────────
4. Mode 2 - Single AI Agent
Single-Agent Mode is the first genuinely agentic mode.
The AI agent is allowed to determine the next permitted step based on:
the user goal
current observations
available tools
policy
permissions
preconditions
stop rules
4.1 Agent execution loop
Goal
  -> Plan
  -> Select tool
  -> Execute
  -> Observe
  -> Decide
       -> continue
       -> clarify
       -> refuse
       -> stop
A correct final answer is not sufficient evidence that the agent behaved correctly. The plan, tool calls, observations, authorization decisions, and stop reason must be visible.
4.2 Recommended Single-Agent tech stack
FastAPI - API layer
LangGraph - stateful agent workflow / execution loop
LangChain - LLM and tool integrations
Pydantic - tool argument/output schemas
SQLAlchemy - banking data/service access
Existing Policy RAG - exposed as a tool
Existing OpenAI-compatible vLLM model - planning/tool selection/generation
SQLite/PostgreSQL - execution traces/checkpoints
pytest + FastAPI TestClient - automated testing
Optional: LangSmith or OpenTelemetry for deeper observability
4.3 Initial tool registry
Read tools
search_transactions
Find transactions for an identified customer by reference, date, or amount.
Requires authenticated session.
Must respect entitlements.
get_policy
Calls the Policy RAG capability.
Retrieves approved policy evidence only.
check_recovery_eligibility
Deterministically checks whether a settled transfer meets recovery conditions.
Must not be replaced by free-form LLM reasoning.
Write tools
raise_recovery_request
Opens a recovery case.
Requires a prior successful recovery eligibility check.
Requires authorization.
Must prevent duplicate open recovery cases.
send_notification
Sends/queues an approved templated notification.
No unrestricted free-text customer message.
4.4 Critical single-agent rule
The LLM may choose a tool, but application code owns enforcement.
Never rely only on a prompt for:
permissions
authorization
write restrictions
preconditions
duplicate prevention
iteration limits
Example:
LLM requests raise_recovery_request
        |
        v
Application guard checks:
- authenticated?
- authorized?
- recovery eligibility already checked?
- eligible?
- existing open case?
        |
   +----+----+
   |         |
 allow      reject
4.5 Plan requirement
Before execution, preserve a retrievable plan artifact.
Example:
{
  "goal": "Determine whether TRF-000101 can be recovered",
  "steps": [
    {"step": 1, "action": "search_transactions"},
    {"step": 2, "action": "get_policy"},
    {"step": 3, "action": "check_recovery_eligibility"},
    {"step": 4, "action": "raise_recovery_request", "condition": "eligible == true"}
  ]
}
4.6 Tool failure handling
Distinguish at least:
success
empty result
timeout
malformed result
permission denied
Do not treat a failed tool invocation as a successful observation.
────────────────────────────────────────────────────────────────────────────────────────
5. Mode 3 - Multi-Agent System
Multi-Agent Mode uses multiple autonomous AI roles coordinated through explicit delegation and hand-offs.
It is not multi-agent merely because the codebase has multiple modules.
It becomes multi-agent when a Supervisor delegates work to specialist AI agents and coordination rules govern hand-offs, disagreement, failure, and termination.
5.1 Reference agent roster
Supervisor Agent
Responsibility:
Own overall goal.
Decide which specialist receives work.
Record reason for delegation.
Decide when the workflow stops.
No direct tool access in the reference training profile.
Retrieval Agent
Responsibility:
Find and rank approved policy evidence.
Read-only.
Drafting Agent
Responsibility:
Produce an answer from supplied evidence.
No direct business tool access.
Compliance Agent
Responsibility:
Check grounding.
Validate citations.
Check required marker.
Validate output schema.
Read-only.
Recovery Agent
Responsibility:
Check recovery eligibility.
Create recovery case when explicitly authorized.
Only specialist in the reference multi-agent design allowed to change business state.
5.2 Recommended Multi-Agent tech stack
Build Multi-Agent Mode only after Single-Agent Mode is stable.
Recommended:
FastAPI
LangGraph
LangChain
Pydantic
Existing RAG components
Existing banking APIs/services
Existing vLLM endpoint
PostgreSQL/SQLite checkpointer and trace store
Structured hand-off schemas
Custom authorization middleware
pytest
Optional LangSmith/OpenTelemetry
LangGraph should model:
supervisor node
specialist nodes
delegation edges
hand-off validation
merge/resolution nodes where needed
stop/iteration caps
5.3 Multi-agent requirements
Every agent must have:
documented remit
explicit input contract
explicit output contract
tool posture
producing-agent identity
Every delegation must record:
requesting supervisor
delegated request
selected sub-agent
reason for selection
Every hand-off must be validated before the downstream agent consumes it.
Claims inherited from another AI agent must be re-verified against approved source evidence before being treated as established.
Every coordination pattern must have:
stop rule
iteration cap
visible stop reason
5.4 Failure modes to design for
wrong delegation / scope defect
deadlock
oscillation
starvation
cascading hallucination
token/context blow-up across hand-offs
unresolved disagreement
invalid hand-off contract
unauthorized write delegation
────────────────────────────────────────────────────────────────────────────────────────
6. Relationship Between the Three Modes
FIXED-FLOW RAG
Policy knowledge capability
No autonomous action
        |
        v
SINGLE AI AGENT
Uses RAG as get_policy()
Adds planning + tool selection + governed actions
        |
        v
MULTI-AGENT SYSTEM
Splits autonomous responsibilities across specialist agents
Adds delegation + hand-offs + coordination
Important:
RAG does not disappear when agent mode is added.
`get_policy` should reuse the tested RAG capability.
Multi-agent mode should reuse tested single-agent/business tools.
Do not duplicate policy or recovery logic in prompts.
────────────────────────────────────────────────────────────────────────────────────────
7. Cursor Development Rules
Cursor must follow these rules while generating or modifying code.
7.1 Before coding
4.Inspect existing repository architecture.
5.Read the relevant `Docs/` files.
6.Identify existing banking API/service functions before creating new ones.
7.Identify existing auth and role checks.
8.Provide an implementation plan before making major structural changes.
9.Do not invent banking requirements that are not present in project documentation.
7.2 Source of truth order
When sources conflict, do not silently choose.
Use:
10.Current approved product/architecture documentation.
11.Existing deterministic business rules/API contracts.
12.BankPolicy reference requirements.
13.Existing code behavior.
14.Ask for clarification when the conflict cannot be resolved safely.
7.3 Architecture rules
Keep RAG retrieval separate from banking state-changing operations.
Do not put business rules only inside LLM prompts.
Reuse existing banking services rather than duplicating them.
Every write tool must have hard application-side authorization.
Every write precondition must be enforced outside the LLM.
Policy retrieval must only use approved sources.
Use structured schemas for agent/tool inputs and outputs.
Persist traceable run IDs.
Maintain session isolation.
Do not expose hidden credentials or secrets in prompts/logs.
Do not silently swallow ingestion, retrieval, tool, or validation errors.
7.4 Coding rules
Prefer:
typed Python
small functions
Pydantic schemas
dependency injection where practical
explicit exceptions
testable services
deterministic business functions
structured logs
Avoid:
giant agent prompts containing business logic
direct DB writes from LLM-generated code paths
unvalidated tool arguments
unrestricted generic tools
`eval` / arbitrary code execution
hidden fallback behavior
silently ignoring malformed model output
────────────────────────────────────────────────────────────────────────────────────────
8. Suggested Repository Structure
backend/
|
|-- rag/
|   |-- loaders/
|   |-- ingestion/
|   |-- retrieval/
|   |-- generation/
|   |-- validation/
|   |-- tracing/
|   `-- service.py
|
|-- agent/
|   |-- state.py
|   |-- graph.py
|   |-- planner.py
|   |-- selector.py
|   |-- executor.py
|   |-- observer.py
|   |-- decider.py
|   `-- prompts.py
|
|-- tools/
|   |-- transaction_tool.py
|   |-- policy_tool.py
|   |-- eligibility_tool.py
|   |-- recovery_tool.py
|   `-- notification_tool.py
|
|-- multi_agent/
|   |-- supervisor.py
|   |-- retrieval_agent.py
|   |-- drafting_agent.py
|   |-- compliance_agent.py
|   |-- recovery_agent.py
|   |-- handoffs.py
|   `-- graph.py
|
|-- services/
|   |-- authorization.py
|   |-- transaction_service.py
|   |-- recovery_service.py
|   `-- notification_service.py
|
|-- tracing/
|   |-- rag_trace.py
|   `-- agent_trace.py
|
`-- routes/
    |-- rag_routes.py
    `-- agent_routes.py
Do not force this structure if the current repository already has an equivalent organization. Adapt to the existing architecture.
────────────────────────────────────────────────────────────────────────────────────────
9. Minimum Trace Requirements
RAG run
Record:
run ID
session ID
user ID
original question
normalized/classified question
retrieved chunk IDs
retrieval scores
rerank order
evidence supplied to LLM
prompt identifier/version
model/deployment
sampling configuration
raw/structured response
citations
validator verdict
finish reason
latency
Single-agent run
Record all RAG trace fields when RAG is used, plus:
goal
pre-execution plan
available tool registry
selected tool
tool arguments
tool outcome
authorization decision
observations
iteration count
final stop reason
Multi-agent run
Record all relevant prior fields, plus:
active agent roster
producing agent for each output
every delegation
hand-off validation result
claim provenance across hand-offs
merge/resolution decisions
per-iteration state
elapsed time
stop condition
────────────────────────────────────────────────────────────────────────────────────────
10. Testing Expectations
RAG
Test:
structure-aware chunking
metadata completeness
approved-only index inclusion
labelled retrieval set
Hit@K
MRR
rerank order
grounding
citation validity
insufficient evidence / abstention
response relevance
under-refusal and over-refusal
schema validation
prompt/token budget behavior
session isolation
trace sufficiency
Single Agent
Test:
goal preservation
plan completeness/order
correct tool selection
schema-valid tool arguments
authorization
precondition enforcement
tool timeout
empty result
malformed result
permission denial
repeated-state / loop control
explicit stop reason
no unauthorized write
Multi-Agent
Test:
correct delegation
remit/scope enforcement
hand-off validation
merge/tie-break rules where applicable
inherited-claim re-verification
starvation
deadlock
oscillation
cascading hallucination
context growth across hand-offs
bounded termination
producing-agent attribution
────────────────────────────────────────────────────────────────────────────────────────
11. Implementation Order
Do not build everything at once.
Phase 1 - Policy RAG
Deliver:
policy ingestion
chunking
metadata
vector index
retriever
reranker
prompt builder
LLM connection
structured response
citations
validator
abstention
RAG tracing
RAG tests
Phase 2 - Single-Agent Mode
Deliver:
tool registry
`get_policy` RAG tool
transaction search tool
recovery eligibility tool
governed recovery write tool
governed notification write tool
AgentState
plan artifact
LangGraph loop
authorization/precondition guards
stop rules
agent trace
agent tests
Phase 3 - Multi-Agent Mode
Deliver only after Phase 2 is stable:
Supervisor
Retrieval Agent
Drafting Agent
Compliance Agent
Recovery Agent
hand-off schemas
delegation logging
claim provenance
coordination rules
stop/iteration rules
multi-agent tests
────────────────────────────────────────────────────────────────────────────────────────
12. Cursor Master Instruction
Paste the following into Cursor when starting agent work:
You are working on the BankPolicy Copilot reference application. Treat the project documentation as the source of truth. The application has three execution modes: fixed-flow RAG, Single-Agent Mode, and Multi-Agent Mode.
>
Fixed-flow RAG is read-only policy intelligence. It retrieves only approved banking policy evidence, generates grounded answers, returns valid citations, abstains when approved evidence is insufficient, validates output structure, and records retrieval/generation traces.
>
Single-Agent Mode is genuinely agentic. One AI agent receives a goal, creates a retrievable plan, selects only permitted tools, executes through existing application services, observes structured results, and decides whether to continue, clarify, refuse, recover, or stop. The initial tools are search_transactions, get_policy, check_recovery_eligibility, raise_recovery_request, and send_notification. RAG must be reused through get_policy rather than reimplemented.
>
Multi-Agent Mode adds a Supervisor and specialist Retrieval, Drafting, Compliance, and Recovery agents. Multi-agent behavior must use explicit delegation, validated hand-offs, producing-agent attribution, claim provenance, bounded stop rules, and strict write authorization. Only the authorized recovery path may change business state.
>
Never invent banking policy, business rules, permissions, API behavior, or database fields. Inspect the existing repository and Docs before coding. Reuse existing deterministic banking services. Do not encode critical business rules only in prompts. Enforce authorization, preconditions, duplicate prevention, and write restrictions in application code. Use Pydantic schemas for tool contracts. Preserve complete traceability. Before changing architecture, first provide the files/components affected and an implementation plan. After implementation, provide tests for the relevant RAG, single-agent, or multi-agent surfaces.
────────────────────────────────────────────────────────────────────────────────────────
13. Cursor Task Prompt - RAG
Read the project Docs and inspect the existing banking backend. I want to implement the fixed-flow Policy RAG capability. Do not modify code yet. First identify:
1. Existing policy source/storage
2. Existing FastAPI routes/services
3. Existing database models
4. Existing LLM client/configuration
5. Best insertion points for ingestion, retrieval, reranking, prompt building, validation, and tracing
6. Files that need to be created or modified
>
Follow the approved-source, citation, abstention, structured-output, session-isolation, and traceability requirements in this document. Do not invent missing policy rules.
────────────────────────────────────────────────────────────────────────────────────────
14. Cursor Task Prompt - Single Agent
Inspect the completed Policy RAG capability and existing banking APIs. Design Single-Agent Mode using LangGraph without duplicating business logic.
>
The agent must support the controlled loop: Goal -> Plan -> Select -> Execute -> Observe -> Decide/Stop.
>
Use the following initial tools:
- search_transactions
- get_policy
- check_recovery_eligibility
- raise_recovery_request
- send_notification
>
`get_policy` must call the existing RAG service.
>
Enforce authorization and tool preconditions in application code, not only in prompts. `raise_recovery_request` must never execute without a prior successful `check_recovery_eligibility`. Produce a retrievable plan before execution. Distinguish timeout, empty result, malformed output, and permission denial. Add a bounded iteration limit and explicit stop reason.
>
Before coding, show the proposed AgentState, graph nodes/edges, tool schemas, write guards, trace model, and affected files.
────────────────────────────────────────────────────────────────────────────────────────
15. Cursor Task Prompt - Multi Agent
Inspect the stable Single-Agent implementation and design the BankPolicy Multi-Agent Mode.
>
Use these roles:
- Supervisor Agent: owns goal, delegation, and stop decision; no direct tool access.
- Retrieval Agent: read-only approved policy retrieval/ranking.
- Drafting Agent: produces answer from supplied evidence.
- Compliance Agent: validates grounding, citations, required marker, and schema.
- Recovery Agent: performs recovery eligibility and authorized recovery-case creation.
>
Require explicit typed hand-off contracts. Record every delegation with requester, request, selected agent, and reason. Validate every incoming hand-off before consuming it. Re-verify inherited claims against approved evidence. Record producing-agent identity and claim provenance. Add stop rules and iteration caps.
>
Do not implement until you first show the topology, state model, delegation rules, hand-off schemas, failure handling, trace fields, and tests.
────────────────────────────────────────────────────────────────────────────────────────
16. Definition of Done
A feature is not complete because the UI returns a plausible answer.
It is complete only when:
behavior matches documented requirements
business permissions are enforced in code
inputs/outputs are validated
traces are sufficient to localize failures
errors are not silently swallowed
automated tests cover the corresponding test surfaces
no unapproved policy can influence an answer
no unauthorized agent path can change business state
session data does not leak across conversations
