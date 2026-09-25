# BankPolicy Copilot

Internal GenAI exam application for bank customer-service agents. Phase A covers the
system of record (web UI + REST API). Assistant modes add deterministic RAG (no external
LLM) and a governed Agent Mode tool loop on the same services.

## Stack

- Python 3.12, FastAPI, Uvicorn
- PostgreSQL 16
- SQLAlchemy 2, Alembic
- One Docker image on port 8080

## Quick start (Docker)

```bash
docker compose up --build
```

Then seed (`docker compose exec app python bp.py seed --state S0`) and open:

- http://localhost:8080/ — redirects to the sign-in screen
- http://localhost:8080/api/v1/me — REST (bearer token from `POST /api/v1/auth/token`)
- http://localhost:8080/api/openapi.json
- http://localhost:8080/healthz · /readyz · /version

PostgreSQL is on `localhost:5433` (`bankpolicy` / `bankpolicy` / `bankpolicy`).

## Local development

```bash
python -m venv .venv
.venv\Scripts\activate          # Windows
pip install -r requirements.txt
copy .env.example .env

docker compose up -d db
python bp.py migrate
python bp.py seed --state S0
uvicorn app.main:app --reload --port 8080
```

## Configuration

| Variable | Default | Meaning |
|---|---|---|
| `BP_DATABASE_URL` | required | SQLAlchemy URL |
| `BP_DB_SCHEMA` | `bankpolicy` | Schema this instance owns |
| `BP_MODE` | `conventional` | `conventional` \| `rag` \| `agent` \| `multi_agent` |
| `BP_FIXED_NOW` | `2026-10-01T09:00:00+05:30` | Business clock; empty = real time |
| `BP_TIMEZONE` | `Asia/Kolkata` | Display zone |
| `BP_SECRET_KEY` | required | Session and API token signing key |
| `BP_AUTO_MIGRATE` | `false` | Run migrations at startup when true |
| `BP_STATE` | `S0` | Named seed state |
| `BP_LOG_LEVEL` | `info` | Log level |
| `BP_DEFECTS` | empty | Comma-separated training defect ids (`SD-01`, `SD-02`) |

The business clock is the only source of "now". Nothing else should call the system clock.
No outbound connections except the database.

## CLI

```bash
python bp.py migrate
python bp.py seed --state S0
python bp.py reset --state S0   # truncate schema content and reseed
python bp.py db-ping
python bp.py capabilities
python bp.py export-requirements
```

## REST API (`/api/v1`)

Auth: `POST /auth/token` (JSON or form username/password) returns a bearer token.
`GET /me` accepts bearer or the signed session cookie.

Resources: customers, transfers (+ cancel), eligibility checks, recovery cases, fraud
report / clear flag, cases (approve / reject / transition / notes), notification
templates / preview / create, policies, audit (team_lead).

Error shape everywhere:

```json
{"error":{"code":"...","message":"...","policy_refs":["P02"],"request_id":"..."}}
```

Write paths call `app/rules.py`, `app/access.py`, and `app/audit.py` through
`app/services/` — the same rules as the UI.

## Assistant modes

Set `BP_MODE=rag` or `BP_MODE=agent`.

- **rag**: `POST /api/v1/assistant/ask` retrieves seeded policy chunks, returns a cited
  answer, and persists a run record. No external LLM.
- **agent**: `POST /api/v1/assistant/agent/runs` stores a plan, runs read tools, pauses on
  writes; `.../approve` executes the write via real services and audit.
- **multi_agent**: supervisor page at `/assistant/multi/{id}` with retrieval, drafting,
  compliance and recovery specialists (seeded hand-offs). API:
  `GET /api/v1/assistant/multi/runs/{id}`.
- In `conventional` mode those endpoints return **404** (`MODE_FENCE`).

Training defects (switchboard): set `BP_DEFECTS=SD-01` (wrong 60-day recovery window) or
`SD-02` (5,000 EUR approval threshold). Active ids appear on `/version` and in
`bp capabilities`.

## Package contract

See [package.yaml](package.yaml). Modes available: conventional, rag, agent.

## Sandbox users

Every seeded user shares the sandbox password **`sandbox-pass`**.

| Username | Password | User id | Role | Business lines | Jurisdictions | Display name |
|---|---|---|---|---|---|---|
| `asha` | `sandbox-pass` | USR-001 | `cs_agent` | retail | IN, EU | Asha Rao |
| `ben` | `sandbox-pass` | USR-002 | `cs_agent` | business | EU | Ben Okafor |
| `chitra` | `sandbox-pass` | USR-003 | `team_lead` | retail, business | IN, EU | Chitra Menon |

## Screens

| Path | Screen | Notes |
|---|---|---|
| `/dashboard` | 02 Dashboard | Case counters, my open cases, recently viewed |
| `/customers?q=` | 03 Customer search | Entitlement-scoped; max 50 rows |
| `/customers/{id}` | 04 Customer profile | Accounts, recent transfers |
| `/transfers` | 05 Transfers | Filters; max 50 rows |
| `/transfers/{id}` | 06 Transfer detail | Status badge, actions, timeline |
| `/transfers/{id}/recovery` | 08 Recovery | Eligibility then raise case |
| `/cases`, `/cases/{id}` | 10 Cases | Approve/reject for team leads |
| `/notifications` | 11 Notifications | Approved templates only |
| `/policies` | 12 Policy library | BR-11 visibility |
| `/audit` | 13 Audit | Team lead only |
| `/assistant` | 14 RAG assistant | rag / agent modes |
| `/assistant/agent/{id}` | 15 Agent run | agent mode only |

## Seed state S0

`python bp.py seed --state S0` (or `reset`) writes users, 40 customers, accounts,
transfers, cases, policies, notification templates, audit rows, and policy **chunks**
for retrieval.

Canonical transfer: `TRF-000101` (international, EUR 5,000, Settled 30 Sep 2026).

## Verifying

```bash
docker compose up -d db
python bp.py migrate
python bp.py seed --state S0
python -m pytest -q
```

## Licence

Application code is written for ITB under Verity's contract. Third-party packages are
MIT / BSD / Apache 2.0 / PostgreSQL licence equivalents; see [THIRD_PARTY.md](THIRD_PARTY.md).
