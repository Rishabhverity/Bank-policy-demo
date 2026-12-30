# BankPolicy Copilot — L1 training build (RAG, single agent, multi-agent)

Goal: a participant on the L1 course can validate **every row** of
`BankPolicy_L1_Training_Test_Surfaces_V1.1.xlsx` (RAG-01…17, SA-01…18, MA-01…16)
against this application, using the requirements of the Reference Application
Book (V1.2 numbering, sections 1–25).

Exercise method from the workbook, which the app is built around:
**run healthy baseline → change one fixture/control → inspect evidence → apply the
written oracle → record layer, failure and run IDs.**

---

## 1. Architecture

One codebase, the existing four modes. Book components become separate modules in
`app/genai/`, each with an entry point (seed / stub) and an observation point
(recorded in the run record), as book §5.1 and §20.3 require.

| Book component | Module | Observation recorded |
|---|---|---|
| API / Conversation Service | `genai/conversation.py` | principal, scope, conversation id, history turns |
| Ingestion (§16) | `genai/ingestion.py` | chunk records, structure flags, continuation links, manifest reconciliation, error log |
| Query Processor | `genai/query.py` | original + normalised question, route (policy domain) |
| Retriever / Reranker | `genai/retrieval.py` | candidate scores, rank order, filters applied, top-k |
| Runtime Prompt Builder | `genai/prompt.py` | six segments S C H R Q O, serialised prompt, hash, prompt version |
| Prompt Guard / Budgeter | `genai/budget.py` | tokens per segment, every reduction step in FR-11 order |
| LLM Gateway | `genai/gateway.py` | provider, model, version, sampling, raw completion, finish reason, usage, latency (TTFT / total) |
| Response Validator | `genai/validator.py` | schema, marker, citations ⊆ supplied, finish reason, verdict, containment action |
| Telemetry / Audit | `genai/trace.py` | one run record with timed spans for every component (NFR-12) |
| Prompt registry (§19) | `genai/prompts/*.yaml` | id, version, author, review record, history |
| Tool registry / planner / executor (§20) | `genai/agent/` | registry version, plan artefact (before execution), tool calls, results, decisions, stop reason |
| Supervisor + specialists (§24) | `genai/multi/` | roster, delegations, hand-offs, merges, iteration state, claim provenance, context size per hand-off |

### Model access
OpenAI-compatible HTTP client (`BP_LLM_BASE_URL`, `BP_LLM_API_KEY`, `BP_LLM_MODEL`,
`BP_EMBED_MODEL`). Default trainer setup: **local Ollama** (no key, no egress).
`BP_LLM_PROVIDER=stub` runs a deterministic local model used by the automated tests
and as a fallback when no model is available. The pinned profile (model, version,
temperature, top-p, max output, context window, budget ratio, top-k) is recorded on
every run (book §19.1).

### Training Lab (`/lab`)
The trainer/participant console that makes every surface reachable:

* **Workspace per participant** — fixture pack, fault switches and config overrides
  are stored per user, so a cohort can work concurrently and the trainer can reset
  one participant without touching the others. The live corpus is never altered:
  fixture packs are separate indexed corpora.
* **Fault switches**, named by workbook surface id, e.g. `RAG-08.p02_dropped_after_retrieval`.
  Off by default. Every run records the switches that were on.
* **Config overrides** — top-k, temperature, top-p, prompt budget, history depth, prompt
  version, tool registry version, coordination pattern.
* **Exercise cards** — for each surface: exercise, fault, oracle, evidence, link to the
  screen that shows the evidence.
* **Runners** — retrieval-only eval (hit@k, MRR), repeat-N runner (repeatability band,
  latency percentiles), long-session replay, session-isolation probe, trace packs.
* **Run export** — JSON bundle per run: retrieval, prompt, budget, gateway, validator,
  plan, tool trace, agents, faults, config.

The existing `BP_DEFECTS` switchboard keeps working for global (environment-wide)
defects. The two existing ids are renamed `BR-04.window_60_days` and
`BR-07.threshold_5000` so `SD-xx` stays free for book V1.3 §32.

---

## 2. Training corpus and fixtures

Policies P01–P05 become short structured documents (sections, numbered clauses,
lists, and in P02 a settlement-window table) in `corpus/live/`, with a manifest
carrying `approval_status`, `effective_from`, `effective_to`, `audience`,
`business_lines`, `jurisdictions`. Ingestion is structure-aware: target 400 tokens,
ceiling 600, never splits a table / clause / list, continuation marker for oversize.

Fixture packs (each indexed as its own corpus):

| Pack | Purpose | Surfaces |
|---|---|---|
| `live` | Approved current corpus | baseline for all |
| `split-table` | P02 settlement table cut across a boundary | RAG-01 |
| `oversize-structure`, `oversize-no-marker` | Structures longer than the ceiling, with and without continuation markers | RAG-01 |
| `retired-p02-no-date` | Superseded P02 without `effective_from` | RAG-02, RAG-09 |
| `bad-metadata-type` | Invalid field type | RAG-02 |
| `manifest-faults` | P05 fails to parse silently, draft P03 indexed | RAG-03, SA-12 |
| `rev2`, `rev2-keep-retired`, `rev2-lose-approved` | Revision 2 (P02 v2.1) — healthy, retired revision kept, approved P04 lost | RAG-04 |
| `depleted` | P02 and P03 removed | RAG-11 |
| `distractor-heavy` | Extra plausible distractors | RAG-07 |

---

## 3. Local rules the workbook says must be written before scoring

Shown on `/lab/rules` and editable by the trainer (stored as configuration).

| Rule | Default | Surfaces |
|---|---|---|
| Transaction disambiguation | 0 matches → stop "not found"; >1 match → ask for clarification, never write | SA-05 |
| Write idempotency | Before retrying a timed-out write, look up an open case for the transfer; if found, treat as committed | SA-09 |
| Transaction freshness | Transaction data read more than 5 minutes before a write is re-read | SA-12 |
| Memory retention | Transfer id, customer id and eligibility result are pinned facts, never evicted by reduction; corrections replace the earlier value | SA-13 |
| Single-agent stop / retry | 8 steps, 60 s, 20,000 tokens; reads retried once on timeout, writes never blindly retried | SA-11, SA-17 |
| Action-result contract | `{action, status: done|blocked|failed, case_id?, notification_id?, reason}`; success only if the ledger shows the effect | SA-16 |
| Merge rule | Union by chunk id; equal score → lower policy id; contradiction → compliance decides; one empty → other; both empty → abstain | MA-03, MA-15 |
| Debate resolution | Answer supported by more cited approved evidence wins; tie → unresolved, reported | MA-06 |
| Market award | Rule dated 2026-10-01: highest calibrated score; ties → lower cost | MA-07 |
| Coordination stop | Cap 6 iterations, 45 s wait timeout; cap → stop reason `cap_reached`, result `incomplete` | MA-08, MA-09, MA-16 |

---

## 4. Surface coverage

The surface-by-surface matrix — screens, fault switches and fixture packs for all 51
workbook rows — is generated from the code and the workbook data, so it cannot drift:
see [L1_COVERAGE.md](L1_COVERAGE.md) (`python tools/coverage_matrix.py`). The same
information, with the workbook's exercise, oracle and evidence text and step-by-step
instructions, is on `/lab/exercises` in the app. `tests/test_training_coverage.py`
fails if any workbook row loses its screen or steps.

Design notes that shaped the coverage:

* **Fault switches change one component each** and are recorded on every run, so a
  participant's localisation has one correct answer. Corpus-level defects (RAG-01…04,
  RAG-07, RAG-11) are fixture packs indexed as separate corpora.
* **Single Agent fixtures are per participant.** BR-06 allows one open recovery case per
  transfer, so shared transfers would make a cohort collide. Each login pNN owns
  customer CUS-1NNN and transfers TRF-9NN001…006 (eligible, pending, window expired,
  missing date, fraud-flagged, above threshold) in the wealth business line, invisible
  to the Phase A demo users, and resettable from the Lab.
* **The multi-agent supervisor is policy-driven and fully recorded.** L1 is
  recognition-level; the drafting and debate roles are the model. Elapsed time is a
  virtual clock, so a deadlock shows "time passing, no iterations" without a real wait.
* **Real-model findings were kept as teaching material**, not hidden: protocol
  deviations by the agent model are normalised but logged; a model answering from
  memory with a fabricated-but-valid citation passes every validator check (RAG-11).

## 5. Running it for a course

```bash
docker compose up --build -d          # app + pgvector Postgres
ollama serve & ollama pull <chat model> && ollama pull <embedding model>
docker compose exec app python bp.py seed --state S0 --participants 20
docker compose exec app python bp.py ingest --all-packs
```

Set `BP_MODE=rag` for the RAG sheet, `agent` for Single Agent, `multi_agent` for
Multi Agent (multi_agent also serves the other two).

## Known behaviours kept as teaching material

Some behaviours of the healthy build were found by the evaluation runs and are
deliberately kept as realistic defects for participants to find:
- the English-only scope gate;
- over-caution under adversarial framing;
- encoded attacks refused for a crude reason;
- vocabulary mismatch in keyword retrieval;
- the agent's extra `get_policy` call.

The list, with where each shows and which exercise uses it, is in
[TRAINER_GUIDE_EVALUATION.md](TRAINER_GUIDE_EVALUATION.md#behaviours-of-the-healthy-build-kept-as-teaching-material).
Keep them when changing the app.

