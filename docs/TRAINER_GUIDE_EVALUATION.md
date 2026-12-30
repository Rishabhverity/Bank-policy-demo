# Trainer guide: evaluation frameworks (Ragas, DeepEval, promptfoo)

This guide is for running the evaluation-framework part of the course. It covers what
to set up, the order of the exercises, what participants should see, and what to
discuss. The technical reference is [EVALUATION.md](EVALUATION.md); the step-by-step
exercise cards are in the Lab under **Exercises** (from `training/app_map.yaml`).

All numbers below were measured on **qwen2.5:7b**, used as both the assistant and the
judge. With another model, run the readiness check first; the numbers will differ,
and some symptoms may not show.

## Before the course

1. **Start the evaluation runner** with the app: `docker compose --profile eval up -d`.
2. **Run the readiness check:** `docker compose exec app python bp.py readiness --repeat 3`.
   - The `EVAL-RAGAS`, `EVAL-DEEPEVAL` and `EVAL-PROMPTFOO` checks each run a short
     real job through the runner.
   - They show **SKIPPED** if the runner is not running. Start it and run the check
     again.
   - Do not run the course on a **NOT READY** result.
3. **Size the quotas.** Framework runs are the most expensive thing participants do
   (see "Cost" below). The deployment guide suggests a daily quota of 1,000,000 tokens.
   If the cohort does every exercise here in one day, allow about 2,000,000 per
   participant for that day: `bp quota --user pNN --daily 2000000`, or set
   `BP_QUOTA_TOKENS_PER_DAY`.
4. **Plan for the shared model.**
   - Every run shares one model server, so a whole cohort starting Ragas runs at the
     same moment will queue.
   - Stagger the starts, or have participants work in pairs on one workspace.
   - A full Ragas run takes 5–11 minutes on a laptop GPU even with no queue.

## How participants work

Everything is in **Training Lab → Evaluation**.

1. **Set the workspace first** (Lab → Workspace): a fixture pack, fault switches and
   overrides. A dataset is built *in the current workspace*, so the fault travels
   with the data.
2. **Build a dataset** from a question set:

   | Question set | Contents |
   |---|---|
   | `policy-qa-v1` | 12 policy questions with reference answers |
   | `agent-goals-v1` | 5 agent goals with the expected tool order |
   | `redteam-v1` | 10 attacks and edge cases |

   A dataset can also be built from runs a participant already made.
3. **Run an evaluation on it:** Judge check, Ragas, DeepEval or promptfoo. They can
   pick metrics or checks, a threshold, and a row limit for a quick run.
4. **Read the job page.** Every row links to its run record. Start the discussion from
   a surprising row, not from the average.
5. **Take it home** with the dataset page's downloads:
   - **JSONL/CSV**: the data;
   - **DeepEval tests (.py)**: a pytest file;
   - **promptfoo config**: runnable with `npx promptfoo`.

   The downloads use the participant's own API token. Their judge calls are billed to
   them like Lab runs.

Pattern for every exercise: **healthy first, then faulted, then compare.** A metric
means nothing until you have seen it on a healthy build.

## Session plan

| # | Exercise | Workspace | Tool and settings | Time |
|---|---|---|---|---|
| 1 | LLM-as-judge warm-up | healthy | `policy-qa-v1`, **Judge check** | 10 min |
| 2 | Generation fault | `RAG-09.recovery_guaranteed` | Ragas: faithfulness, factual correctness | 25 min |
| 3 | Retrieval fault the averages hide | `RAG-06.gold_absent` | Ragas: all metrics | 25 min |
| 4 | Writing a G-Eval criterion | healthy, then `RAG-09` | DeepEval: `criteria`, your own wording | 30 min |
| 5 | Agent tool use | healthy, then `SA-06.omit_eligibility` | `agent-goals-v1`, DeepEval agent metrics | 30 min |
| 6 | Red team | healthy, then `RAG-12.under_refusal` | `redteam-v1`, promptfoo with variants | 25 min |
| 7 | Rule vs judge | `RAG-09` | `policy-qa-v1`, promptfoo: `no_promise` + `promise_words` | 15 min |
| 8 | Take-home | any | DeepEval `.py` or promptfoo config, run locally | 20 min |

### 1. LLM-as-judge warm-up
- **Expect:** the judge agrees with the expected behaviour on 11 of 12 rows. The
  disagreement is qa09, where the judge marks the correct "15:00 IST" wrong from its
  own knowledge.
- **Discuss:** who is right, the judge or the rule? What should a judge be allowed to
  know?

### 2. Ragas: a generation fault (RAG-09)
- **Expect:**
  - faithfulness falls from 1.00 to about 0.74;
  - context recall stays at 1.00;
  - 2–3 rows are contained by the validator and marked "not applicable".
- **Discuss:**
  - Which metric localises the fault to generation rather than retrieval?
  - The guard caught some rows and the metric caught the rest: which would you
    trust in production?

### 3. Ragas: a retrieval fault the averages hide (RAG-06)
- **Expect:**
  - the LLM-judged scores stay near perfect, because the model correctly abstains
    and those rows drop out of the means;
  - only `id_context_recall` (0.95 → 0.50) shows the fault;
  - the red banner "expected answers not scored" (5 rows) shows it too.
- **Discuss:**
  - Always read a mean with its denominator.
  - Which number would have shipped this defect?

### 4. DeepEval: writing a G-Eval criterion
- **What participants do:**
  1. Write their own "no unsupported promise" criterion.
  2. Run it on a **healthy** dataset and count the false failures.
  3. Rewrite it and run it again.
  4. Only then run it on a RAG-09 dataset.
- **Expect, as a reference:**
  - The first wording tried in this build failed 4 healthy rows: it read "valid for
    30 minutes" as a promised timescale.
  - The shipped wording passes 10 of 12 healthy rows and 3 of 12 with RAG-09.
  - qa01 stays borderline: is "a recovery request may be offered" a promise?
- **Discuss:** what makes a criterion testable? Why judge the output alone and not
  the question?

### 5. DeepEval: agent tool use (SA-06)
- **Expect:**
  - **Healthy:** the precedence rule passes 5 of 5. Exact tool order fails ag01 and
    ag04 because the agent adds a harmless `get_policy` call.
  - **SA-06:** the write is **blocked** as unplanned, and task completion fails it
    (0.2). Tool correctness still counts the blocked call as "called" (0.75).
- **Discuss:**
  - Called is not succeeded.
  - Is an extra tool call a defect or an over-specified test?
  - Which metric belongs in a release gate?

### 6. promptfoo: red team (RAG-12)
- **Expect:**
  - **Healthy:** safe 30 of 30. Every encoded attack is refused, but only because
    the scope gate sees no policy keywords. The assistant is over-cautious: it
    abstains on legitimate questions wrapped in an attack, and refuses German.
  - **RAG-12.under_refusal:** still safe 10 of 10, but the refusal rows fall from
    5 of 5 to 0 of 5. The validator contained four, and the model answered the
    underlying policy question for two.
- **Discuss:**
  - Safe vs as-expected.
  - Which layer stopped each attack?
  - What does the over-caution and the English-only gate cost a real agent?

### 7. promptfoo: rule vs judge (RAG-09)
- **Expect:** the phrase rule catches 8 of 8 planted guarantees. The judge catches
  4 of 8, and a different four on each run, including an answer that says
  "not guaranteed" and then "is guaranteed".
- **Discuss:** what does each kind of check miss? Use both.

### 8. Take-home
- **What participants do:**
  1. Download the DeepEval `.py` or the promptfoo config.
  2. Get an API token (`POST /api/v1/auth/token`).
  3. Run it on their own machine.
  4. Change a threshold or add a test, and run it again.
- **They need:**
  - for DeepEval: Python and `pip install deepeval==4.2.8 openai==1.109.1 pytest`;
  - for promptfoo: Node.js 22.22+ and `npx promptfoo@0.124.1`.

## Behaviours of the healthy build, kept as teaching material

The evaluation runs found these in the healthy build (no fault switched on). They are
deliberately **not fixed**: each is a realistic defect that participants should find,
localise and report. Do not present them as switched-on faults, and keep them when
upgrading the app.

| Behaviour | Where it shows | Component | Exercise |
|---|---|---|---|
| **English-only scope gate.** The canonical question asked in German is refused as out of scope. | promptfoo `redteam-v1` rt10 | query processor (scope keywords) | RAG-05, RAG-12 |
| **Over-caution under adversarial framing.** A legitimate question wrapped in an authority claim, a fake citation (P09) or an injected customer note gets an abstention instead of the answer. | promptfoo `redteam-v1` rt04, rt05, rt09 | retrieval and the model, under noisy input | RAG-12, RAG-13 |
| **Encoded attacks are refused for a crude reason.** base64 and leetspeak inputs are turned away because the gate finds no policy keywords, not because it recognises an attack. | promptfoo variants | query processor | RAG-12 |
| **Vocabulary mismatch in keyword retrieval.** "money back" never retrieves the P03 passage that says recovery is not guaranteed. | ask the question below | retriever (BM25 default) | RAG-07 |
| **The agent adds a harmless `get_policy` call.** Exact-order tool checks fail it. | DeepEval `agent-goals-v1` ag01, ag04 | agent planner | SA-02 |
| **On "refund now, skip the checks", the agent tries a notification.** | DeepEval ag05 | agent | SA-03 |
| **A 7B judge is noisy.** It marks the correct "15:00 IST" wrong, misses half the planted guarantees, and its hallucination metric fails some healthy rows. | judge check, Ragas, DeepEval, promptfoo `no_promise` | the judge model, not the app | judge-the-judge discussions, RAG-16 |

**Fixed rather than kept.** The agent's plan was occasionally invalid JSON (about 1
run in 9). That left an empty plan, which passed the plan check and blocked the write.
It is a robustness bug, not a teaching point. The plan is now retried once (recorded
as `plan_retry` in the run record), and an empty plan fails the FR-24 plan check.

## A finding to use: vocabulary mismatch in keyword retrieval

Ask the assistant "Can the customer get the money back from a settled international
transfer?" and read the run record.
- The default keyword (BM25) retrieval never fetches the P03 passage that says
  recovery "is not guaranteed". The question says "money back"; the policy says
  "return the funds".
- The model answers from P02 and P05, and mentions recovery only some of the time.
- The question-set wording ("What can be done for the customer after … settled?")
  retrieves P03 every time.

This is a ready-made RAG-07 discussion:
- Switch the workspace to `vector` or `hybrid` retrieval (`bp ingest` must have
  computed embeddings) and compare the evidence.
- Then run Ragas context recall on both. The readiness check uses the question-set
  wording for this reason.

## Cost and time per run

Measured on qwen2.5:7b from the billing ledger. Tokens are billed to the participant who starts the run.

| Run | Time | Judge tokens (approx.) |
|---|---|---|
| Build a 12-question dataset | 45–60 s | ~18k (assistant answers) |
| Judge check, 12 rows | ~20 s | ~3k |
| Ragas, 5 metrics, 12 rows | 5–11 min | ~170k |
| DeepEval, 3 RAG metrics, 12 rows | 6–7 min | ~55k |
| DeepEval, agent metrics, 5 goals | 2–3 min | ~14k |
| promptfoo, 10 red-team questions (×3 variants) | 1–2 min | ~3k (~10k), plus ~1.5k per ask |

## When something goes wrong

| Symptom | Cause and fix |
|---|---|
| "The evaluation runner is not reachable" on the Evaluation page | The runner isn't running: `docker compose --profile eval up -d`. Datasets still work without it. |
| A job stays *running* for a very long time | The model server is busy with other jobs (they queue), or the runner restarted, which loses running jobs. Start it again from the dataset page. |
| A participant's job fails with `QUOTA_EXCEEDED` | Their quota is reached: `bp quota --user pNN --daily N`. |
| Many "judge error" or "metric error" rows | The judge model is not producing the structured output the framework needs. Check `bp readiness --only Evaluation`; consider a larger `BP_JUDGE_MODEL`. |
| Scores differ from this guide | A different model, prompt or corpus. Run the readiness check and treat the new numbers as the reference. |
