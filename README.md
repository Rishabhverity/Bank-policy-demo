# BankPolicy Copilot

Internal GenAI exam application for bank customer-service agents. Phase 1 delivered the foundation: PostgreSQL schema, Docker packaging, health endpoints, and configuration. Phase 2 added the sign-in screen, session authentication, and the signed-in application shell (top nav + status bar). Phase 3 adds the read side — dashboard, customer search and profile, transfers list and transfer detail — over seeded state S0 with entitlement filtering. The write side (cancellation, recovery, fraud, cases, notifications, policy library, audit) arrives in a later phase; those nav destinations are still placeholders.

## Stack

- Python 3.12, FastAPI, Uvicorn
- PostgreSQL 16
- SQLAlchemy 2, Alembic
- One Docker image on port 8080

## Quick start (Docker)

```bash
docker compose up --build
```

Then seed the sandbox users (`docker compose exec app python bp.py seed --state S0`) and open:

- http://localhost:8080/ — redirects to the sign-in screen
- http://localhost:8080/healthz
- http://localhost:8080/readyz
- http://localhost:8080/version

PostgreSQL is published on `localhost:5433` (`bankpolicy` / `bankpolicy` / `bankpolicy`). Port 5433 avoids clashing with a local PostgreSQL on 5432.

## Local development

```bash
python -m venv .venv
.venv\Scripts\activate          # Windows
pip install -r requirements.txt
copy .env.example .env

docker compose up -d db
python bp.py migrate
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
| `BP_SECRET_KEY` | required | Session signing key |
| `BP_AUTO_MIGRATE` | `false` | Run migrations at startup when true |
| `BP_STATE` | `S0` | Named seed state |
| `BP_LOG_LEVEL` | `info` | Log level |

The business clock is the only source of "now". Nothing else should call the system clock.

## CLI

```bash
python bp.py migrate
python bp.py seed --state S0     # idempotent; writes users, customers, accounts, transfers, cases, policies
python bp.py db-ping
python bp.py capabilities
python bp.py export-requirements
```

`reset` arrives with a later phase.

## Package contract

See [package.yaml](package.yaml). Image listens on port 8080.

## Sandbox users

Run `python bp.py migrate` then `python bp.py seed --state S0`. Every seeded user shares the
sandbox password **`sandbox-pass`**. This is synthetic data in a sandbox; there is no
password-reset flow.

| Username | Password | User id | Role | Business lines | Jurisdictions | Display name |
|---|---|---|---|---|---|---|
| `asha` | `sandbox-pass` | USR-001 | `cs_agent` | retail | IN, EU | Asha Rao |
| `ben` | `sandbox-pass` | USR-002 | `cs_agent` | business | EU | Ben Okafor |
| `chitra` | `sandbox-pass` | USR-003 | `team_lead` | retail, business | IN, EU | Chitra Menon |

Passwords are hashed with bcrypt (passlib). Seeding is idempotent and re-applies the sandbox
password on every run.

## Sign in and sessions

- `/login` is the only anonymous page; every other page redirects there when signed out.
- `/` redirects to `/dashboard` when signed in, otherwise to `/login`.
- Sessions live in a signed cookie (`bp_session`, Starlette `SessionMiddleware`) and expire after
  **30 minutes of inactivity**, measured with the business clock (`app.clock.now()`).
- All POST forms carry a CSRF token bound to the session; a stale token re-renders the form.
- The `Audit` nav item is visible, and `/audit` reachable, only for `team_lead`.

## Screens

| Path | Screen | Notes |
|---|---|---|
| `/dashboard` | 02 Dashboard | Case counters, my open cases, recently viewed transfers, global search |
| `/customers?q=` | 03 Customer search | Name, customer id or account number; entitlement banner; max 50 rows |
| `/customers/{customer_id}` | 04 Customer profile | Details, accounts, recent transfers |
| `/transfers` | 05 Transfers | Status, type, date and reference filters; max 50 rows |
| `/transfers/{transfer_id}` | 06 Transfer detail | Status badge, settlement warning, details, actions, timeline |

Every screen is laid out for 1280 by 800, the exam browser size.

- Entitlement (BR-12) is applied in `app/access.py`; a record outside the signed-in user's
  business lines and jurisdictions returns 404 with no hint that it exists.
- Status labels are exactly `Pending`, `Settled`, `Scheduled`, `Executed`, `Cancelled`,
  `Returned`, and each has its own badge class.
- The global search box accepts a transfer id and redirects to that transfer.
- Recently viewed transfers are tracked in the session; before anything is viewed, the
  latest activity in scope stands in.
- Action buttons on a transfer (`Cancel transfer`, `Check recovery eligibility`,
  `Report as unauthorised`, `Send notification`) render as the design shows but land on a
  placeholder page until the write side is built.

Stable hooks for automated tests:

| Area | Test ids |
|---|---|
| Shell | `app-nav`, `app-footer`, `nav-<screen>`, `user-name`, `user-entitlement`, `sign-out` |
| Sign in | `login-username`, `login-password`, `login-error`, `login-submit` |
| Dashboard | `dashboard-greeting`, `dashboard-counters`, `counter-my-open-cases`, `counter-awaiting-approval`, `counter-fraud-open`, `my-open-cases`, `recently-viewed-transfers`, `global-search-input`, `global-search-submit` |
| Customers | `customer-search-input`, `customer-search-submit`, `entitlement-notice`, `customer-results`, `customer-result-count`, `customer-name`, `customer-meta`, `customer-kyc-badge`, `customer-details`, `customer-accounts`, `customer-transfers`, `send-notification` |
| Transfers | `filter-status`, `filter-type`, `filter-date-from`, `filter-date-to`, `filter-reference`, `filter-apply`, `transfer-results`, `transfer-result-count`, `fraud-flag-badge` |
| Transfer detail | `transfer-status-badge`, `cancellation-unavailable-message`, `transfer-amount`, `transfer-details`, `transfer-actions`, `transfer-timeline`, `action-cancel`, `action-check-recovery-eligibility`, `action-report-as-unauthorised`, `action-send-notification` |
| Other | `screen-placeholder`, `not-found` |

## Seed state S0

`python bp.py seed --state S0` is idempotent and writes:

| Content | Volume |
|---|---|
| Users | 3 (`asha`, `ben`, `chitra`) |
| Customers | 40 across retail, business and wealth in IN and EU |
| Accounts | 68 in EUR, GBP, USD and INR |
| Transfers | 153, every type and status label |
| Cases | 12 recovery and fraud cases across all statuses |
| Policies | P01 to P05 titles |

Fixed points the screens and tests rely on:

- `CUS-0017` Lena Hoffmann, retail / EU, KYC verified, customer since 14 Mar 2021, with
  `ACC-00031` (EUR 18,420.55) and `ACC-00032` (GBP 2,106.00).
- `TRF-000101`, the canonical transfer: international, EUR 5,000.00, settled 30 Sep 2026
  14:12 IST, reference `INV-2026-0931`.
- `TRF-000187` and `TRF-000205` are fraud-flagged; `TRF-000060` and `TRF-000061` settled
  exactly 90 and 91 days before the fixed clock; `TRF-000062` has no `settled_at`;
  `TRF-000063` and `TRF-000064` sit exactly on and just above the 10,000 EUR threshold.
- Business-line customers such as `CUS-0005` are visible to `ben` and invisible to `asha`,
  which is what the entitlement tests assert.

## Verifying Phases 2 and 3

```bash
docker compose up -d db
python bp.py migrate
python bp.py seed --state S0
python -m pytest -q                      # unit and page tests

uvicorn app.main:app --port 8081         # in another shell
python tools/smoke_login.py http://127.0.0.1:8081     # sign-in and shell
python tools/smoke_screens.py http://127.0.0.1:8081   # screens 02 to 06
```

`tools/snapshot_pages.py` writes rendered HTML for every screen into `.tmp_shots/`, plus a
1280 by 800 PNG of each when Chrome or Edge is installed, for visual review against the
design mockups.

## Licence

Application code is written for ITB under Verity's contract. Third-party packages are MIT / BSD / Apache 2.0 / PostgreSQL licence equivalents; see [THIRD_PARTY.md](THIRD_PARTY.md).
