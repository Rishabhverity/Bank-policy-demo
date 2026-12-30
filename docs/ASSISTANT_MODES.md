# BankPolicy assistant modes — context brief

Use this as background for another model. It describes how the three assistant modes in this repo were built, what they share, and what they must not be confused with.

## What this app is

BankPolicy Copilot is a FastAPI + Jinja sandbox bank. Postgres holds customers, transfers, cases, and approved policy text. The assistant sits on top of that bank. It does not replace the banking UI.

Switch modes with `BP_MODE` in `.env`, then restart the app. One process runs one mode.

| `BP_MODE` | What is available |
|---|---|
| `conventional` | Banking UI and API only. Assistant routes are fenced. |
| `rag` | Policy chatbot only. |
| `agent` | Policy chatbot plus the single-agent tool loop. |
| `multi_agent` | Policy chatbot, the single-agent loop, and the multi-agent coordinator. `agent_allowed()` is true for both `agent` and `multi_agent`. |

Local app: `http://127.0.0.1:8080`. Sign-in: `asha` / `sandbox-pass`. Database: Postgres on port `5433`. Optional LLM: Ollama at `BP_LLM_BASE_URL` (default model `llama3.2:latest`). If the gateway is empty, generation uses a deterministic offline composer. Query embeddings prefer a local vector so chat and embed models are not swapped.

There is no LangGraph, CrewAI, AutoGen, or similar framework. All three modes are custom Python.

## Shared pieces

These are reused. They are not a shared “agent brain”.

- Auth and entitlements (`SessionUser`, what the signed-in agent may see).
- Banking services: transfers, eligibility, recovery cases, notifications.
- Policy corpus P01–P05 (EUR, USD, INR; cancellation, recovery, domestic, fraud) stored as chunks.
- RAG modules: `app/rag/query.py`, `retrieve.py`, `generate.py`, `schemas.py`.
- Pydantic models and `RunRecord` rows in Postgres (trace of each run).
- Required answer marker: `REQ_POLICY_01`.
- Abstention text, exact: `Insufficient approved policy evidence.`

Run ids are prefix-scoped and numeric (`RUN-000001`, `MAR-000001`). Non-numeric suffixes such as `MAR-SMOKE1` must not be used; they used to crash id generation.

## Mode 1 — basic assistant (fixed-flow RAG)

**Purpose:** answer a policy question from approved policy text. It does not search transfers, open cases, or send notifications.

**Code:** `app/rag/` called from `app/assistant/ask.py` and `app/rag/service.py`. UI: `GET /assistant`, `POST /assistant/ask`. API: `POST /api/v1/assistant/ask`.

**How it was built:** a straight pipeline, not a planner.

```
user question + chat history
  → understand_query()     deterministic rewrite (no LLM)
  → retrieve()             embed query, score chunks, entitlement filter, top-k
  → generate_answer()      Ollama or offline compose, from those chunks only
  → validate_policy_answer()
  → save RunRecord
```

`understand_query` maps casual words onto policy vocabulary (rupee/INR, dollar/USD, “money back” → recovery, “stop the payment” → cancellation) and tags domain, status, and currency. Retrieval uses that rewritten query. Generation still sees the original question plus a short session history so follow-ups stay grounded.

Answers must cite policy ids that were actually retrieved. Off-topic questions abstain and do not get unrelated chunks fed to the model. The evidence panel shows the chunks. The chat box on `/assistant` is always this pipeline, even when `BP_MODE` is `agent` or `multi_agent`. Typing in the chat box does not start an agent.

**Limits:** it cannot list a customer’s fraud cases or act on a transfer. It only talks about policy text it retrieved.

## Mode 2 — single agent

**Purpose:** one agent, one goal, a fixed tool plan, with a human approving every write.

**Code:** `app/assistant/agent.py` plus the tool registry in `app/assistant/tools.py`. UI: `/assistant/agent/new` then `/assistant/agent/{run_id}`. API: `POST /api/v1/assistant/agent/runs`, then `POST .../approve` and `POST .../stop`.

**How it was built:** a deterministic loop, not an LLM that chooses tools.

```
Goal → Plan → Execute next step → Observe → pause on write or stop
```

`_plan_for_goal` builds the plan in code. If the goal mentions recovery, a `TRF-` id, “settled”, or an amount like 5,000, the plan is five steps:

1. `search_transactions` (read)
2. `get_policy` for P03 (read; this calls the same RAG retrieve/generate path)
3. `check_recovery_eligibility` (read)
4. `raise_recovery_request` (write — waits for Approve)
5. `send_notification` (write — waits for Approve)

Any other goal is a short plan: search, then `get_policy` for P02. There is no free tool choice and no second agent.

Read tools run immediately. Write tools set the run to `awaiting_approval` until the user approves. Cap is 8 steps. Stop reasons include `completed`, `user_stop`, and `iteration_cap`.

`/assistant/agent/new` always starts this goal: “Recover settled transfer TRF-000060 for the customer”. Other goals go through the API.

**Important:** this loop does not delegate. One record, one plan, one principal. Multi-agent must not be implemented by adding more steps here.

## Mode 3 — multi-agent

**Purpose:** a supervisor delegates a goal to specialists. Only one specialist may change bank state, and only after a compliance check.

**Code:** package `app/multi_agent/`. `app/assistant/multi_agent.py` is only a facade so older imports keep working. UI: `/assistant/multi/new` (always reruns the seeded TRF-000101 demo). API for real goals: `POST /api/v1/assistant/multi/runs` with `{"goal":"..."}`.

**How it was built:** a custom sequential coordinator. It does not import or call `app/assistant/agent.py`. No shared planner, no shared tool-choice loop.

```
User goal
  → Supervisor          no tools; classifies the goal and decides who runs
  → Retrieval           RAG retrieve only; returns chunk ids and bodies
  → Drafting            generate_answer on those chunks only; cannot retrieve again
  → Compliance          validate marker, citations ⊆ evidence, schema
  → Recovery            only if the goal needs it; the only writer
  → Supervisor stop
```

Roster and allowed edges live in `app/multi_agent/roster.py`. Handoffs are Pydantic models in `handoffs.py` and are validated before the next specialist runs. Invalid edge, missing evidence, missing draft, or recovery without `compliance_pass` stops the run (`invalid_handoff`). Shared state for one run is the `Blackboard` in `state.py`. Cap is 4 specialist hand-offs.

Supervisor rules (`supervisor.py`):

- Needs Recovery if the goal contains recover, recovery, cancel, cancelled, eligibility, or “raise recovery”.
- Allows a write only if the goal contains “raise”.
- Policy-only goals skip Recovery (`skipped`) and stop after Compliance.

Recovery calls the same banking functions as the single agent (`check_recovery_eligibility`, `raise_recovery_request`) but only from the Recovery specialist, and only after compliance passed. It does not send notifications. Eligibility failures (open case, fraud flag, 90-day window, not international/settled, unknown transfer) come back as a stop reason such as `eligibility_blocked`. They do not open a case.

`/assistant/multi/new` ignores a custom goal and reruns the demo about TRF-000101. Use the API to test other prompts.

## How the three differ

| | Basic assistant | Single agent | Multi-agent |
|---|---|---|---|
| Who decides the next step | Fixed pipeline | One planner function | Supervisor |
| Uses tools | No | Yes, one agent, all tools | Only Retrieval (read) and Recovery (read + optional write) |
| Can change bank data | No | Yes, after human Approve | Yes, only Recovery, and only if the goal says “raise” and Compliance passed |
| Human approval | No | Required for writes | No separate approve step; the word “raise” is the authorization |
| Answer grounding | RAG validate | `get_policy` tool uses RAG | Drafting + Compliance specialist |
| Entry | Chat box | `/assistant/agent/...` | `/assistant/multi/...` or multi API |

## Seeded facts useful for tests

- Policies: P01–P05. Recovery policy is P03. Fraud is P05. Domestic/INR is P04.
- `TRF-000101`: settled international EUR 5,000, recovery case already open. Eligibility returns `CASE_ALREADY_OPEN`.
- `TRF-000060`: settled in July 2026. By October 2026 the 90-day recovery window has expired.
- `TRF-000187`: fraud-flagged. Recovery is refused with `FRAUD_FLAGGED`.
- `TRF-000036`: example of a settled international transfer that was eligible on 2026-10-19 (filler data; re-check if the database is reseeded).
- Recovery window is 90 days (`SD-01` shortens it to 60). Team-lead approval threshold is 10,000 EUR (`SD-02` lowers it to 5,000).

## What not to assume

- The chat box is not the single-agent or multi-agent runner.
- Multi-agent is not “the single agent with five tools”.
- Specialists do not talk to each other in free text. They pass validated handoff payloads.
- Drafting must not call retrieval. Supervisor must not call write APIs.
- Compliance cannot be forced to fail from a normal user prompt. A fail means the draft broke the marker or citation rules.
- Listing “my fraud cases” is out of scope until a read specialist with case tools exists. RAG will not invent that list.
