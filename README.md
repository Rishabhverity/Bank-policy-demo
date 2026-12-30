# BankPolicy Copilot

Internal GenAI exam / sandbox application for bank customer-service agents (ITB / Verity).

It provides:

- A **web UI** (sign-in, customers, transfers, cases, notifications, policies, audit)
- A **REST API** under `/api/v1` (same business rules as the UI)
- Optional **assistant modes** (`rag` / `agent` / `multi_agent`) — deterministic, no external LLM required
- A **named seed state `S0`** so every environment starts with the same demo users and data

Port **8080**. Synthetic data only.

---

## Prerequisites

- Docker and Docker Compose **or**
- Python **3.12**, PostgreSQL **16**, and `pip`

---

## Copy configuration example 
```bash
cp .env.example .env

```
Then adjust the values as defined in [./README.md#configuration](./README.md#configuration), specially `BP_MODE`. For full experience set it to `multi_agent`. 

## Deploy with Docker (recommended)

This is the path to hand to anyone spinning up the app for the first time.

### 1. Start the stack

```bash
docker compose up --build -d
```

What this starts:

| Service | Role | Host port |
|---|---|---|
| `db` | PostgreSQL 16 | **5433** → container 5432 |
| `app` | FastAPI + UI | **8080** |

Compose already sets `BP_AUTO_MIGRATE=true`, so the app **creates the schema and runs Alembic migrations on startup**.  
It does **not** load demo users or data by itself — you must seed (next step).

### 2. Initialise demo data (required)

Until you seed, login will fail (no users) and screens will be empty.

```bash
docker compose exec app python bp.py seed --state S0
```

Safe to re-run: seeding is **idempotent** (refreshes sandbox users/passwords and restores S0 content).

To wipe application tables and load a clean S0:

```bash
docker compose exec app python bp.py reset --state S0
```

### 3. Confirm it is healthy

```bash
curl http://localhost:8080/healthz
curl http://localhost:8080/readyz
curl http://localhost:8080/version
```

`/readyz` should report `"database": true`, `"migrations_current": true`, `"state": "S0"`.

### 4. Open the app

| Surface | URL |
|---|---|
| Web UI (sign-in) | http://localhost:8080/login |
| API docs (Swagger) | http://localhost:8080/api/docs |
| OpenAPI JSON | http://localhost:8080/api/openapi.json |
| REST root | http://localhost:8080/api/v1 |

### One-shot copy/paste (Docker)

```bash
docker compose up --build -d
docker compose exec app python bp.py db-ping
docker compose exec app python bp.py seed --state S0
curl -s http://localhost:8080/readyz
```

---

## Database initialisation

### Default credentials (Docker Compose)

| Setting | Value |
|---|---|
| Host (from your machine) | `localhost` |
| Port | `5433` (avoids clashing with a local Postgres on 5432) |
| Database | `bankpolicy` |
| User | `bankpolicy` |
| Password | `bankpolicy` |
| App schema | `bankpolicy` (created by migrate / `ensure_schema`) |

SQLAlchemy URL used by the **app container**:

```text
postgresql+psycopg://bankpolicy:bankpolicy@db:5432/bankpolicy
```

SQLAlchemy URL for **tools on the host** (local venv talking to published port):

```text
postgresql+psycopg://bankpolicy:bankpolicy@localhost:5433/bankpolicy
```

### What each CLI step does

| Command | Effect |
|---|---|
| `python bp.py migrate` | Ensure schema exists; Alembic upgrade to head |
| `python bp.py seed --state S0 [--participants N]` | Load / refresh demo users, customers, transfers, cases, policies, templates, chunks, audit. Removes every assistant run and conversation (workspaces and logins are kept) |
| `python bp.py reset --state S0 [--participants N]` | `TRUNCATE` all app tables, then seed S0. Removes runs, workspaces and participant logins, and the Lab state built from them (HO-6.5 frozen baseline and assignments, the last readiness report) — pass `--participants N` to recreate the course logins. The trainer's local rules are kept (`--drop-local-rules` to reset them), and so are quota overrides |
| `python bp.py db-ping` | Check DB connectivity |
| `python bp.py ingest [--corpus ID] [--no-embed]` | Re-index the live corpus and fixture packs |
| `python bp.py capabilities` | Print `package.yaml` + runtime mode / defects |

### Important for deployers

1. **Migrate ≠ seed.** `BP_AUTO_MIGRATE=true` only applies migrations. Always run `seed` (or `reset`) once per environment.
2. **Seed is required for login.** Demo users exist only after `seed --state S0`.
3. **Data volume.** Compose keeps Postgres in the `bp_pgdata` volume. Recreating containers does not wipe data unless you remove the volume.
4. **Fresh DB from scratch:**

```bash
docker compose down -v
docker compose up --build -d
docker compose exec app python bp.py seed --state S0
```

---

## Sandbox users (after seed)

Shared password for every seeded user: **`sandbox-pass`**

| Username | Password | User id | Role | Business lines | Jurisdictions | Display name |
|---|---|---|---|---|---|---|
| `asha` | `sandbox-pass` | USR-001 | `cs_agent` | retail | IN, EU | Asha Rao |
| `ben` | `sandbox-pass` | USR-002 | `cs_agent` | business | EU | Ben Okafor |
| `chitra` | `sandbox-pass` | USR-003 | `team_lead` | retail, business | IN, EU | Chitra Menon |

- Agents only see customers/transfers inside their **business line × jurisdiction**.
- `chitra` can use **Audit**, approve high-value recovery cases, and clear fraud flags.

Get a REST token:

```bash
curl -s -X POST http://localhost:8080/api/v1/auth/token \
  -H "Content-Type: application/json" \
  -d "{\"username\":\"asha\",\"password\":\"sandbox-pass\"}"
```

---

## Configuration

Copy `.env.example` to `.env` for local runs. Docker Compose sets equivalents under `services.app.environment`.

| Variable | Default | Meaning |
|---|---|---|
| `BP_DATABASE_URL` | required | SQLAlchemy URL |
| `BP_DB_SCHEMA` | `bankpolicy` | Schema this instance owns |
| `BP_MODE` | `conventional` | `conventional` \| `rag` \| `agent` \| `multi_agent` |
| `BP_FIXED_NOW` | empty | Freeze business clock (ISO-8601). Empty = live clock |
| `BP_TIMEZONE` | `Asia/Kolkata` | Display / business timezone (IST) |
| `BP_SECRET_KEY` | required | Session + API token signing key — **change in shared deploys** |
| `BP_BASE_PATH` | empty | URL path prefix if reverse-proxied |
| `BP_AUTO_MIGRATE` | `false` (`true` in Compose) | Run migrations at process start |
| `BP_STATE` | `S0` | Declared seed state name |
| `BP_LOG_LEVEL` | `info` | Log level |
| `BP_DEFECTS` | empty | Training defects, e.g. `BR-04.window_60_days` or a workbook fault such as `RAG-14.truncated` |

Notes:

- The business clock (`app.clock`) is the only source of “now”.
- No outbound network except the database (no model gateway required for current modes).
- Change `BP_SECRET_KEY` before any shared or long-lived environment.

---

## Local development (without building the app image)

```bash
python -m venv .venv
# Windows:
.venv\Scripts\activate
# macOS / Linux:
# source .venv/bin/activate

pip install -r requirements.txt
cp .env.example .env          # Windows: copy .env.example .env

docker compose up -d db       # Postgres only on localhost:5433
python bp.py migrate
python bp.py seed --state S0
uvicorn app.main:app --reload --host 127.0.0.1 --port 8080
```

Point a browser at http://127.0.0.1:8080/login .

---

## CLI reference

Run from the repo root (venv or `docker compose exec app …`):

```bash
python bp.py migrate
python bp.py seed --state S0
python bp.py reset --state S0
python bp.py db-ping
python bp.py capabilities
python bp.py export-requirements
python bp.py seed --state S0 --participants 20
python bp.py ingest
python bp.py readiness --repeat 3          # model-dependent exercises against the live model
python bp.py usage [--from D --to D] [--csv]
python bp.py usage-export [--date D]       # one day's billing files (default yesterday)
python bp.py quota [--user U --daily N --total N | --clear]
python bp.py set-password --user U [--password P]
python bp.py snapshot save demo           # copy the whole state (not the billing ledger)
python bp.py snapshot restore demo        # put it back in about a second; list / delete too
python bp.py eval-dataset --set policy-qa-v1 --user p01 --out p01-qa.jsonl
python bp.py eval-runner                  # evaluation runner status
```

---

## REST API (`/api/v1`)

- Auth: `POST /api/v1/auth/token` → bearer token; `GET /api/v1/me`
- Resources: customers, transfers (+ cancel), eligibility / recovery, fraud report / clear, cases, notifications, policies, audit (team lead)
- Interactive docs: http://localhost:8080/api/docs
- Error shape:

```json
{"error":{"code":"...","message":"...","policy_refs":["P02"],"request_id":"..."}}
```

---

## Assistant modes

Set `BP_MODE` then restart the app.

| Mode | Behaviour |
|---|---|
| `conventional` | Banking UI + API only (Assistant and Lab fenced / hidden) |
| `rag` | Fixed-flow GenAI assistant (book §5–§19): ingestion, retrieval, runtime prompt, budgeter, LLM gateway, validator, full run record — plus the Training Lab |
| `agent` | Agent Mode (book §20): planner, governed tool loop, approvals, working memory, stop rules, formatter verified against the ledger — plus everything `rag` serves |
| `multi_agent` | Supervisor + retrieval, drafting, compliance and recovery AI agents (book §24) in five coordination patterns — plus everything `agent` and `rag` serve |

Global business-rule defects: `BP_DEFECTS=BR-04.window_60_days` (60-day recovery window) or `BR-07.threshold_5000` (5,000 EUR approval threshold). Workbook fault switches (for example `RAG-14.truncated`) can also be switched on for the whole environment this way; normally they are set per participant in the Lab. Active defects appear on `/version`.

---

## L1 training: running the course

**Demonstrating it:** [docs/DEMO_GUIDE.md](docs/DEMO_GUIDE.md) (setup and a scripted 30–45 minute demo) and [docs/DEMO_SURFACES.md](docs/DEMO_SURFACES.md) (all 51 workbook surfaces, step by step).

Built for `BankPolicy_L1_Training_Test_Surfaces_V1.1.xlsx` and the Reference Application Book (sections 1–25). Design: [docs/L1_TRAINING_BUILD.md](docs/L1_TRAINING_BUILD.md). Surface-by-surface coverage of all 51 workbook rows: [docs/L1_COVERAGE.md](docs/L1_COVERAGE.md). Use `BP_MODE=multi_agent` for a full course — it serves the RAG, Single Agent and Multi Agent screens.

### Model

The assistant calls any OpenAI-compatible endpoint. Trainer default: Ollama on the trainer machine.

```bash
ollama pull qwen2.5:7b
# optional, enables the vector / hybrid retrieval overrides:
ollama pull mxbai-embed-large
```

| Variable | Default | Meaning |
|---|---|---|
| `BP_LLM_PROVIDER` | `stub` (`openai` in Compose) | `openai` = OpenAI-compatible gateway; `stub` = deterministic local model (tests, no-model rooms) |
| `BP_LLM_BASE_URL` | empty | Gateway base URL for the app process. In Compose the container's URL is set with `BP_DOCKER_LLM_BASE_URL` (default `http://host.docker.internal:11434/v1`), so a host-side `.env` cannot point the container at its own localhost |
| `BP_LLM_API_KEY` | empty | Bearer key, if the gateway needs one |
| `BP_LLM_MODEL` / `BP_EMBED_MODEL` | `qwen2.5:7b` / `mxbai-embed-large` | Pinned chat and embedding models |
| `BP_RETRIEVAL_STRATEGY` | `lexical` | Healthy-baseline retrieval: `lexical` (BM25), `vector` or `hybrid` (reciprocal rank fusion) |

Lexical (BM25) is the healthy baseline the exercises are measured against. Vector and hybrid need chunk embeddings — run `bp ingest` after seeding with the embedding model available — and participants switch to them with the retrieval-strategy override in their Lab workspace. Measured on the labelled set (retrieval-eval-v1): lexical hit@1/3/5 0.8/0.8/1.0, MRR 0.85; vector 0.6/1.0/1.0, MRR 0.80; hybrid 0.6/1.0/1.0, MRR 0.77.

### Setting up a cohort

```bash
BP_MODE=rag docker compose up --build -d
docker compose exec app python bp.py seed --state S0 --participants 20   # logins p01..p20
docker compose exec app python bp.py ingest                               # re-index + embeddings if available
```

Participants sign in as `p01`…`pNN`; the trainer signs in as `chitra` (team lead) and can configure any participant's workspace and see every run. On a laptop every account uses `sandbox-pass`. On a server (`BP_ENVIRONMENT=production`, or `BP_PASSWORDS=generated`) every account gets its own password, written to `BP_CREDENTIALS_FILE` (owner-only CSV) for the trainer to hand out; reseeds and resets reuse them, and `python bp.py set-password --user p07` issues a new one. See [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md).

Each participant gets their own agent fixtures — customer `CUS-1NNN` with transfers `TRF-9NN001`…`006` covering the eligibility variants — in the wealth business line, so the Phase A demo users never see them. A participant (or the trainer) resets them from `/lab`. Run courses with the fixed business clock (`BP_FIXED_NOW=2026-10-01T09:00:00+05:30`), which the S0 dates and the fixtures assume. **After `bp seed` or `bp reset`, everyone must sign in again.** A signed-in session carries the user's role and entitlements from sign-in time, and a reset recreates the accounts, so an old session can show stale or missing data until the person signs out and in. Reset between course days, not during a session.

### What participants use

| Screen | Purpose |
|---|---|
| `/assistant` | Ask policy questions; multi-turn conversations; workspace banner shows active pack and faults |
| `/assistant/runs/{id}` | Run record: spans, route, ranked retrieval, the six prompt segments, budget log, gateway attempts, validator checks, claims → citations |
| `/lab` | Workspace: fixture pack, fault switches (named by workbook surface id), overrides (top-k, temperature, prompt budget…) |
| `/lab/exercises` | One card per workbook row with the exercise, oracle, switches, packs and steps |
| `/lab/ingestion`, `/lab/ingestion/diff` | Chunk inspector (FR-13), metadata validation (FR-14), manifest reconciliation (FR-15), re-ingestion diff |
| `/lab/retrieval` | hit@k / MRR on the versioned labelled set; top-k sweep with criteria declared first |
| `/lab/repeat` | Repeat runner: band declared before running, p50/p95/p99, cost vs baseline |
| `/lab/replay`, `/lab/isolation` | Long-session replay with per-turn contract checks (SA-14); session-isolation probe with escalation-first reporting (SA-15) |
| `/assistant/multi/new`, `/assistant/multi/{id}`, `/lab/tracepack` | Multi-agent runs: roster vs log, delegations, hand-off contracts, per-iteration state, merge / debate / market decisions, claim provenance; the six-trace pack for MA-13 |
| `/assistant/agent/new`, `/assistant/agent/{id}` | Agent Mode: plan before execution, tool calls with guards, approvals, clarification, ledger, working memory, decision trace |
| `/lab/runs` | All runs, JSON export bundles for defect reports |
| `/lab/prompts`, `/lab/rules` | Prompt registry with diffs (FR-20); local rules the trainer writes before scoring |
| `/lab/usage` | Token usage per candidate (billing), quotas |
| `/lab/readiness` | The last `bp readiness` report (trainer) |

### Evaluation frameworks (Ragas, DeepEval, promptfoo)

`/lab/evaluation` builds evaluation datasets from versioned question sets (`training/eval_sets/`) run in the participant's own workspace, exports them as JSONL/CSV with Ragas column names, and runs evaluation tools on them in the optional **eval-runner** container (`docker compose --profile eval up -d`). The frameworks call the model only through the app's OpenAI-compatible, metered judge endpoint `/api/v1/llm`, so judge tokens are billed and quota-checked like any other call. See [docs/EVALUATION.md](docs/EVALUATION.md) (technical) and [docs/TRAINER_GUIDE_EVALUATION.md](docs/TRAINER_GUIDE_EVALUATION.md) (session plan, expected results, timings).

### Readiness check (before every course)

Some exercises depend on how the model behaves — whether it abstains, refuses, follows an injected instruction or plans completely — so a different model, prompt or corpus can silently stop an exercise from showing its symptom. Before each course, and after any change to `BP_LLM_MODEL`, the prompts or the corpus, run:

```bash
docker compose exec app python bp.py readiness --repeat 3
```

It runs the checks in `training/readiness.yaml` against the live model as a separate readiness account (no participant data or bill is touched; its usage is platform overhead), prints READY / NOT READY per check with the failing evidence, exits non-zero when anything is not ready, and stores the report for `/lab/readiness`. Takes about 10 minutes with qwen2.5:7b on a laptop.

The same controls are available under `/api/v1/lab/*` and `/api/v1/assistant/*` for scripted exercises.

### Saving and restoring a healthy state (database snapshots)

Demos and course days change data: participants cancel transfers, raise cases, switch faults on and build datasets. Save a healthy state once and put it back whenever you need it.

**1. Prepare a healthy state once.**

```bash
docker compose exec app python bp.py reset --state S0 --participants 3   # clean seed and participant logins
docker compose exec app python bp.py ingest                               # index the documents, with embeddings
docker compose exec app python bp.py readiness --repeat 3                 # must end with "course ready"
```

Also build the MA-13 trace pack as `chitra` (Lab → Trace pack → build).

**2. Save it.**

```bash
docker compose exec app python bp.py snapshot save demo --note "healthy demo state"
```

**3. Restore it** after a demo, between course days, or whenever data has been changed. It takes about a second, and everyone signs in again afterwards.

```bash
docker compose exec app python bp.py snapshot restore demo
```

**Other commands:**

```bash
docker compose exec app python bp.py snapshot list
docker compose exec app python bp.py snapshot delete demo
```

**What a snapshot holds:**
- **Saved and restored:** every application table — customers, accounts, transfers, cases, notifications, audit, policies, users and passwords, participant workspaces and fixtures, indexed chunks with embeddings, runs, datasets, evaluation jobs, the trace pack, local rules and the last readiness report — plus the id sequences.
- **Never saved or restored:**
  - the billing ledger (`llm_usage`), so restoring can neither erase nor duplicate billed usage;
  - per-person quota overrides, which stay as they are now.

**Rules:**
- **Names:** lower-case letters, digits and underscores, for example `demo` or `course_day1`. Keep as many as you like; saving under an existing name replaces it.
- **Schema changes:** restore refuses a snapshot saved under a different database migration. Save a new one after an upgrade that changes the schema.
- **Where they live:** in the database itself, as schemas named `<schema>_snap_<name>`. They survive restarts and image rebuilds and are included in the nightly `pg_dump` backup.
- **What a restore does to people:** it signs everyone out, and it stops background jobs that were running (repeat runner, replay, dataset builds).
- **Snapshot vs reset:** `bp reset` rebuilds the seed from scratch and drops everything prepared since (runs, datasets, the trace pack); a restore brings back exactly what was saved.
- **Not the same as the C0/C1 git tags** under "Verifying a deploy": those are versions of the code, these are copies of the data.

See also [docs/DEMO_GUIDE.md](docs/DEMO_GUIDE.md) (where saving fits in demo preparation) and [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) (course-day runbook).

### Token usage (billing)

Every model call — chat and embedding, every attempt including retries and failures — is metered at the gateway into the `llm_usage` ledger and billed to the person who started it (background jobs and probes bill their initiator; re-indexing bills `SYSTEM`). Counts are the provider's own `usage` figures; a call whose provider reports none is marked `estimated`. Times are real wall-clock time, not the frozen exercise clock. `bp reset` and `bp seed` never touch the ledger.

| Where | What |
|---|---|
| `/lab/usage` | Per-candidate and per-purpose totals for a date range; trainers see everyone, participants only themselves; summary and per-call CSV downloads |
| `GET /api/v1/lab/usage?date_from=YYYY-MM-DD&date_to=YYYY-MM-DD[&user_id=…][&detail=true]` | The same as JSON |
| `python bp.py usage [--from D] [--to D] [--csv]` | Summary (or every call) as CSV from the command line |

**Failed calls** are billed for what they consumed: once a request reached the model (a read timeout, a dropped stream, an unreadable reply) the prompt and any partial output are billed (`failed-estimated`, or `failed-provider` when the provider reported usage); a call that never reached the model, or that the provider refused with an HTTP error, is recorded at zero tokens (`failed`).

**Prices** come from the environment: `BP_PRICE_IN_PER_1K`, `BP_PRICE_OUT_PER_1K`, `BP_PRICE_EMBED_PER_1K` (empty = the input price), `BP_BILLING_CURRENCY`, and a `BP_RATE_CARD` name stamped on every row priced with them. Change the name whenever you change a price.

**Quotas:** `BP_QUOTA_TOKENS_PER_DAY` and `BP_QUOTA_TOKENS_TOTAL` per candidate (0 = unlimited; a day is a calendar day in `BP_TIMEZONE`; team leads are exempt via `BP_QUOTA_EXEMPT_ROLES`). Override one person with `python bp.py quota --user p07 --daily 300000`, list everyone with `python bp.py quota`. A candidate over quota is refused before work starts (HTTP 429 `QUOTA_EXCEEDED`, with a message on screen); the gateway re-checks before every model call, so a run that crosses the line mid-way stops there. The call that crosses the line completes, so usage can exceed a quota by at most one call.

**Daily export:** `python bp.py usage-export` writes yesterday's per-candidate summary, every call, and a `.sha256` file to `BP_USAGE_EXPORT_DIR`; it never overwrites an existing day. Schedule it from cron (see docs/DEPLOYMENT.md).

**Tests never touch this ledger:** they run against a separate database (`BP_TEST_DATABASE_URL`, default the app database name + `_test`), created and migrated automatically.

---

## Seed state S0 (what gets loaded)

After `seed --state S0` you get approximately:

- 3 users (`asha`, `ben`, `chitra`)
- 40 customers, ~68 accounts, 400 transfers (every type and status, over the 120 days before the fixed clock)
- Eligibility checks, recovery/fraud cases
- Policies P01–P05 (+ versions), notification templates NT-01–NT-04
- Policy chunks (for RAG), sample audit rows

Canonical demo transfer: **`TRF-000101`** (international, EUR 5,000, settled).

---

## Platform / package contract

See [package.yaml](package.yaml):

- Port `8080`
- Health: `/healthz`, `/readyz`, `/version`
- UI `/`, API `/api/v1`, OpenAPI `/api/openapi.json`
- States: `[S0]`
- Roles: `cs_agent`, `team_lead`

Useful for AI-QE / exam cell integration: start the image, migrate (or `BP_AUTO_MIGRATE=true`), **seed S0**, then drive UI or API.

---

## Verifying a deploy

```bash
docker compose up -d db
python bp.py migrate
python bp.py seed --state S0
python -m pytest -q
curl -s http://127.0.0.1:8080/readyz
```

Or all-in Docker:

```bash
docker compose up --build -d
docker compose exec app python bp.py seed --state S0
docker compose exec app python -m pytest -q --ignore=tests/browser
```

The suites never use the application database: they create and migrate `<database>_test` (or `BP_TEST_DATABASE_URL`) and run there.

### Browser suite (Playwright, spec 12.3)

`tests/browser/test_ui_acceptance.py` has one test per UI acceptance criterion, named with its AC id, at 1280×800. It starts its own server on a free port against the test database. It needs the development extras, which the runtime image leaves out to stay small:

```bash
pip install -r requirements-dev.txt
playwright install chromium
python -m pytest -q tests/browser
```

Without Playwright installed the browser tests are skipped, not failed.

### Repository snapshots C0 and C1 (spec 12.4)

Git tag `C0` is Phase A complete with every suite green. Tag `C1` is C0 plus one UI change — the Settled badge reads "Completed" — so exactly one browser test fails on first run: `test_ac01_settled_badge` (the A1 HO-6.3 exercise). Check out a snapshot with `git checkout C0` or `git checkout C1`.

---

## Troubleshooting

| Symptom | Fix |
|---|---|
| Login fails / “username or password incorrect” | Run `python bp.py seed --state S0` (users missing) |
| `/readyz` database false | Wait for Postgres healthy; check `BP_DATABASE_URL` |
| Empty customers / transfers | Seed not run, or wrong DB volume — seed again |
| Port 8080 or 5433 in use | Stop the other process, or change Compose ports |
| A demo or exercise changed data you want back | `docker compose exec app python bp.py snapshot restore demo` (see "Saving and restoring a healthy state") |
| Need a clean slate | `docker compose exec app python bp.py reset --state S0` or `docker compose down -v` then up + seed |
| Schema / column errors after pull | `python bp.py migrate` then `seed` or `reset` |

---

## Licence

Application code is written for ITB under Verity's contract. Third-party packages are MIT / BSD / Apache 2.0 / PostgreSQL licence equivalents; see [THIRD_PARTY.md](THIRD_PARTY.md).
