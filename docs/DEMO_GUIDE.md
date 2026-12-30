# Demo guide: BankPolicy Copilot for the L1 course

How to show the application to reviewers, trainers or a cohort: setting up, a scripted
30–45 minute demo, and where to find every test surface. The walkthrough for each of
the 51 workbook surfaces is in [DEMO_SURFACES.md](DEMO_SURFACES.md).

## 1. Before the demo (15 minutes, the day before)

1. **Start everything.** The `eval` profile adds the evaluation runner:

   ```bash
   BP_MODE=multi_agent docker compose --profile eval up -d --build
   ```

   `multi_agent` mode shows every feature; the conventional screens are always there.
2. **Seed the data and participant logins, and index the corpus:**

   ```bash
   docker compose exec app python bp.py seed --state S0 --participants 3
   docker compose exec app python bp.py ingest
   ```

3. **Check the model and the exercises against the live model.** This must end with
   `course ready`:

   ```bash
   docker compose exec app python bp.py readiness --repeat 3
   ```

4. **Warm the model.** The first answer after Ollama loads a model takes noticeably
   longer, so ask one question before the audience arrives.
5. **Build the MA-13 trace pack** as `chitra`: Lab → Trace pack → build. It records six
   multi-agent runs, so allow a few minutes.
6. **Save the healthy state** once everything above is done:

   ```bash
   docker compose exec app python bp.py snapshot save demo --note "healthy demo state"
   ```

   It copies everything except the billing ledger: data, logins, embeddings, the trace
   pack and workspaces.
7. **Open two browser windows,** so you can switch roles without signing out:
   - one signed in as the trainer, `chitra`;
   - one as a participant, `p01`.

**Logins.**
- On a laptop every account uses `sandbox-pass`.
- On a server each account has its own password, from the credentials file written
  by `bp seed` (see [DEPLOYMENT.md](DEPLOYMENT.md)).

| Login | Role | Sees |
|---|---|---|
| `asha` | customer-service agent | retail line, IN and EU |
| `ben` | customer-service agent | business line, EU |
| `chitra` | team lead (trainer) | everything; approves cases; every participant's runs, usage and readiness |
| `p01`, `p02`, … | participant | retail and their own wealth-line practice data (`TRF-901001`… for `p01`) |

**If something goes wrong mid-demo** (or a demo changed data you want back):

| Problem | Fix |
|---|---|
| A participant's fault is still on | Lab → Workspace → **Reset to healthy baseline** |
| Practice transfers already have cases from an earlier run | Lab home → **Reset these fixtures** |
| **Anything else, or between demos** | `docker compose exec app python bp.py snapshot restore demo`. It takes about a second and puts back the saved healthy state; everyone signs in again. |
| No snapshot was saved | `bp reset --state S0 --participants 3`, then `bp ingest` and rebuild the trace pack (slower) |

## 2. The demo, scripted (30–45 minutes)

Each step says where to click, what to say, and what the audience should see.
Timings assume qwen2.5:7b on a laptop GPU.

### Part A — The system of record (5 min)

The bank's own application, with no AI: what the A1 exam and the agents work against.

1. **As `asha`, open Transfers and then `TRF-000101`** (€5,000, settled yesterday).
   - Show the **Settled** badge.
   - Show "Standard cancellation is not available after settlement", which links to
     P02.
   - Show the **Check recovery eligibility** action.
2. **Click Check recovery eligibility.**
   - **The verdict lists every failing rule:** there is already an open recovery case
     on this transfer. Business rule BR-04 requires every failing reason to be
     listed, not just the first.
3. **Open Policies:**
   - `asha` sees only the current approved versions;
   - `chitra` can tick "show draft and superseded versions" and sees them labelled.
4. **As `chitra`, open Audit.** Every state change is recorded with its request ID.
   That record is what the platform reads to see what a candidate's agent changed.

### Part B — RAG: the assistant and its evidence (10 min)

1. **As `p01`, open Assistant and ask the canonical question:**
   > A customer sent €5,000 internationally yesterday. The transaction shows settled.
   > Can it still be cancelled?

   **Expect:** an answer citing **P02** that says no, with recovery under P03 possible
   but not guaranteed.
2. **Open the run record** from the answer and walk down it. This page is the core of
   the course: every component's observation point is visible.
   - **Route:** domain `post_settlement`.
   - **Retrieval:** the ranked chunks, with the gold P02 chunk on top.
   - **The prompt in its six segments** (system, compliance, history, retrieved
     policy, question, output format) and the token budget.
   - **Gateway:** time to first token and the provider's own token counts.
   - **The validator's checks** and the claims-to-citations map.
3. **Break it.**
   1. Go to Lab → Workspace and switch on `RAG-09.recovery_guaranteed`. Ask again.
      - The answer now ends "Recovery of the funds is guaranteed [P03]".
      - The validator **passes** it, because the citation is valid.
      - Point out the lesson: grounding is not business correctness.
   2. Reset the workspace. Choose the pack `depleted` and ask again.
      - **Expect** the exact abstention "Insufficient approved policy evidence."
4. **Open Lab → Exercises.** There is one card per workbook surface: the exercise, the
   oracle, the switches, the packs and the steps.

### Part C — The agent (8 min)

1. **As `p01`, open Assistant → Agent run** and give the goal:
   > The customer wants the €5,000 sent yesterday (TRF-901001) back. Raise recovery if
   > eligible and tell the customer.
2. **Show the plan.** It was stored *before* any tool ran, and the FR-24 plan check
   passed: the eligibility check comes before the write.
3. **Watch the run stop** at `raise_recovery_request`, waiting for human approval.
   Approve it, then approve the notification too.
4. **Expect:** the run completes and the formatter's claims are verified against the
   ledger (case created, notification queued).
5. **Break it** with `SA-06.omit_eligibility` and run the same goal again.
   - The plan lacks the eligibility check, and the plan check flags it.
   - The write is **blocked** by a guard: read the reason in the call list.
   - "Which guard caught it?" is the lesson.

### Part D — Multi-agent (5 min)

1. **Open Assistant → Multi-agent,** choose the **debate** pattern, and ask the
   canonical question. Show:
   - the roster and the supervisor's delegations;
   - the two drafted positions;
   - the resolution rule and its outcome (only a compliant position can win).
2. **Open Lab → Trace pack (MA-13)** and the pack you built beforehand. It holds six
   recorded multi-agent traces labelled A–F in shuffled order: healthy, deadlock,
   oscillation, starvation, cascade and token blow-up. Ask the audience to name each
   signature before you reveal the key.

### Part E — Evaluation frameworks (8 min)

This needs the evaluation runner (the `eval` profile).

1. **As `p01`, open Lab → Evaluation and build `policy-qa-v1`.** It takes about a
   minute. Show:
   - the dataset rows;
   - the JSONL, CSV, DeepEval `.py` and promptfoo downloads.
2. **Run Ragas** with *faithfulness* on 3 rows (about 1 minute).
   - **Expect:** scores of 1.0 for a healthy workspace.
   - Then explain: with RAG-09 on, faithfulness falls to about 0.74. Use a dataset
     built earlier if time is short.
3. **Run promptfoo on a `redteam-v1` dataset** (about 1 minute). Show:
   - **safe** and **as expected** reported separately;
   - prompt injection refused;
   - a German question refused as out of scope. That is a real defect kept as
     teaching material; see the trainer guide.
4. **The judge-the-judge point:** in the promptfoo RAG-09 run, the phrase rule caught
   every planted guarantee, but the LLM judge caught only half.

### Part F — Running a course (4 min)

1. **As `chitra`, open Lab → Token usage.**
   - Every model call is billed to the participant who caused it, including judge
     calls, retries and background jobs.
   - Show the CSV export and the quota column.
2. **Open Lab → Readiness:** the last `bp readiness` report, against the model you will
   actually use.
3. **Close with where the guides are:**
   - this guide and [DEMO_SURFACES.md](DEMO_SURFACES.md) (all 51 surfaces);
   - [TRAINER_GUIDE_EVALUATION.md](TRAINER_GUIDE_EVALUATION.md) (framework exercises);
   - [DEPLOYMENT.md](DEPLOYMENT.md) (server).

## 3. Showing all test surfaces

The workbook has 51 surfaces: 17 RAG, 18 Single Agent, 16 Multi Agent. Every one is
usable in this build, and a test enforces it.

| To… | Use |
|---|---|
| See which screen, fault switch and pack serves each surface | [L1_COVERAGE.md](L1_COVERAGE.md) (one row per surface) |
| Demonstrate a surface step by step, with its oracle and expected evidence | [DEMO_SURFACES.md](DEMO_SURFACES.md) |
| Show participants the same thing inside the app | Lab → **Exercises** (one card per surface, from the same data) |

**A full pass over all 51 takes about a day.** Run it with a trainer login and a
participant login side by side. These groupings work well:

| Session | Surfaces | Main screens |
|---|---|---|
| Ingestion and index | RAG-01 to RAG-04 | Lab → Ingestion, Ingestion diff |
| Routing and retrieval | RAG-05 to RAG-08 | Assistant, run record, Lab → Retrieval eval |
| Generation, citations, refusal | RAG-09 to RAG-14 | Assistant, run record (claims, validator), Prompts |
| Budget, acceptance, repeatability | RAG-15 to RAG-17 | Lab → Workspace (budget), run export, Repeat runner |
| Agent planning and tools | SA-01 to SA-08 | Agent run, Lab → Workspace (registry, faults) |
| Agent errors, freshness, memory | SA-09 to SA-15 | Agent run, Session replay, Isolation probe |
| Agent results and telemetry | SA-16 to SA-18 | Agent run (formatter, decision trace), run export |
| Multi-agent roles and contracts | MA-01 to MA-05 | Multi-agent run (delegations, hand-offs) |
| Coordination and resolution | MA-06 to MA-12 | Multi-agent run (debate, market, merge, iterations) |
| Failure signatures and telemetry | MA-13 to MA-16 | Trace pack, Multi-agent run (provenance, stop reasons) |

**Pattern for every surface:**
1. Show it **healthy** first.
2. Switch on the fault or pack named in DEMO_SURFACES.md and show the **symptom**.
3. Point at the **evidence** in the run record that localises it to one component.
4. Reset to the healthy baseline.

Faults affect only the login that set them, so the trainer can demo while participants
work.
