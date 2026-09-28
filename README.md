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
| `python bp.py seed --state S0` | Load / refresh demo users, customers, transfers, cases, policies, templates, chunks, audit |
| `python bp.py reset --state S0` | `TRUNCATE` all app tables, then seed S0 |
| `python bp.py db-ping` | Check DB connectivity |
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
| `BP_DEFECTS` | empty | Training defects, e.g. `SD-01` or `SD-01,SD-02` |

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
| `conventional` | Banking UI + API only (Assistant fenced / hidden) |
| `rag` | Policy assistant with deterministic retrieval + citations |
| `agent` | Planned tool loop; write steps need approval |
| `multi_agent` | Supervisor + specialist hand-offs |

Training defects: `BP_DEFECTS=SD-01` (60-day recovery window) or `SD-02` (5,000 EUR approval threshold). Active defects appear on `/version`.

---

## Seed state S0 (what gets loaded)

After `seed --state S0` you get approximately:

- 3 users (`asha`, `ben`, `chitra`)
- 40 customers, ~68 accounts, ~153 transfers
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
docker compose exec app python -m pytest -q
```

---

## Troubleshooting

| Symptom | Fix |
|---|---|
| Login fails / “username or password incorrect” | Run `python bp.py seed --state S0` (users missing) |
| `/readyz` database false | Wait for Postgres healthy; check `BP_DATABASE_URL` |
| Empty customers / transfers | Seed not run, or wrong DB volume — seed again |
| Port 8080 or 5433 in use | Stop the other process, or change Compose ports |
| Need a clean slate | `docker compose exec app python bp.py reset --state S0` or `docker compose down -v` then up + seed |
| Schema / column errors after pull | `python bp.py migrate` then `seed` or `reset` |

---

## Licence

Application code is written for ITB under Verity's contract. Third-party packages are MIT / BSD / Apache 2.0 / PostgreSQL licence equivalents; see [THIRD_PARTY.md](THIRD_PARTY.md).
