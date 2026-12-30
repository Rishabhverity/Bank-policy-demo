# Deploying BankPolicy Copilot for an L1 course

This guide covers running the application on a server for a cohort. Participants use
it in a browser, and their model token usage is billed. Capacity and cohort sizing are
out of scope here and will be settled when the server is chosen (see the end of this
guide).

## 1. What runs where

```
participants' browsers ──HTTPS──▶ reverse proxy (nginx / Caddy, TLS)
                                     │  http://127.0.0.1:8080
                                     ▼
                              app container (FastAPI, one image)
                               │                        │
                 postgres + pgvector (container)    model gateway (OpenAI-compatible:
                 app data + billing ledger           Ollama, vLLM, or a hosted API)
```

- The app speaks plain HTTP on port 8080. TLS ends at the reverse proxy.
- PostgreSQL holds the course data and the **billing ledger** (`llm_usage`). It listens
  on loopback only. Participants and trainers never get database access.
- The model gateway is any OpenAI-compatible endpoint. It must serve the chat model
  (`BP_LLM_MODEL`) and the embedding model (`BP_EMBED_MODEL`).

## 2. Server prerequisites

- Docker Engine with the Compose plugin.
- A DNS name for the course, and a TLS certificate (Caddy obtains one automatically).
- Network reach from the app container to the model gateway. If Ollama runs on the
  same host, the default `http://host.docker.internal:11434/v1` works. Otherwise set
  `BP_DOCKER_LLM_BASE_URL`.
- The models pulled on the gateway, for example `ollama pull qwen2.5:7b` and
  `ollama pull mxbai-embed-large`.

## 3. Configuration: `.env` next to `docker-compose.yml`

Copy this file, fill it in, and keep it readable only by the operator
(`chmod 600 .env`).

```bash
# --- required for a server ---------------------------------------------------
BP_ENVIRONMENT=production
BP_SECRET_KEY=<64 random characters: python -c "import secrets; print(secrets.token_urlsafe(48))">
BP_DB_PASSWORD=<random; only read when the database volume is first created>
BP_APP_BIND=127.0.0.1                 # publish the app on loopback; the proxy is the way in
BP_MODE=multi_agent                   # rag | agent | multi_agent; multi_agent enables every exercise

# --- model gateway ------------------------------------------------------------
BP_LLM_PROVIDER=openai
BP_DOCKER_LLM_BASE_URL=http://host.docker.internal:11434/v1
BP_LLM_API_KEY=<key, or any text for Ollama>
BP_LLM_MODEL=qwen2.5:7b
BP_EMBED_MODEL=mxbai-embed-large

# --- evaluation frameworks (optional; docs/EVALUATION.md) --------------------
BP_JUDGE_MODEL=                       # empty = BP_LLM_MODEL; a larger model gives steadier scores
BP_EVAL_RUNNER_SECRET=<random, 32+ characters>   # the runner refuses jobs without it; required in production
BP_PUBLIC_BASE_URL=https://course.example.com    # downloaded test files point here, never at a request's Host header
BP_EVAL_MAX_RUNNING_JOBS=2                       # per person: dataset builds plus evaluation jobs
# start the runner with: docker compose --profile eval up -d

# --- billing ------------------------------------------------------------------
BP_RATE_CARD=<name for this price list, e.g. qwen7b-selfhost-2026-10>
BP_PRICE_IN_PER_1K=<price per 1,000 prompt tokens>
BP_PRICE_OUT_PER_1K=<price per 1,000 completion tokens>
BP_PRICE_EMBED_PER_1K=<price per 1,000 embedding tokens; empty = the prompt price>
BP_BILLING_CURRENCY=USD
BP_QUOTA_TOKENS_PER_DAY=<tokens per candidate per day; 0 = unlimited>
BP_QUOTA_TOKENS_TOTAL=<tokens per candidate for the whole course; 0 = unlimited>
```

Some values are set by `docker-compose.yml` and stay as they are:

- The fixed course clock (`BP_FIXED_NOW=2026-10-01T09:00:00+05:30`). The exercises and
  seed data are written for it. Metering uses real time regardless.
- `BP_CREDENTIALS_FILE` and `BP_USAGE_EXPORT_DIR`, both on the `bp_exports` volume.

**What `BP_ENVIRONMENT=production` enforces.** The app refuses to start if any of
these holds:

- the secret key is a development value or shorter than 32 characters;
- the deterministic test model (`BP_LLM_PROVIDER=stub`) is configured in an
  assistant mode, so participants would get, and be billed for, canned answers;
- `BP_PASSWORDS=sandbox` is set;
- the course clock is empty.

Production mode also does two things automatically:

- it marks the session cookie `Secure`, so it is only sent over HTTPS;
- it gives every account its own generated password.

**Choosing a quota.** An agent run uses about 15–20k tokens, a RAG question 1.5–3k, and
a 3-run readiness pass about 400k (billed to the readiness account, not a candidate). A
participant doing every exercise in the workbook once uses roughly 300–500k tokens.
Start with a daily quota of 1,000,000 and adjust it from `/lab/usage` after the first
day.

**Prices.** Self-hosted Ollama has no per-token price, so set the price you charge, or
0 to bill raw tokens. Change `BP_RATE_CARD` whenever you change a price. Every ledger
row records the rate card and currency it was priced with, so old rows are never
repriced.

## 4. Reverse proxy

Agent and multi-agent runs take 40–60 seconds on a 7B model, and longer under load.
Proxies usually time out at 60 seconds, so raise the read timeout.

**Caddy** (`/etc/caddy/Caddyfile`):

```
course.example.com {
    reverse_proxy 127.0.0.1:8080 {
        transport http {
            read_timeout 180s
        }
    }
}
```

**nginx:**

```nginx
server {
    listen 443 ssl http2;
    server_name course.example.com;
    ssl_certificate     /etc/letsencrypt/live/course.example.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/course.example.com/privkey.pem;

    location / {
        proxy_pass http://127.0.0.1:8080;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto https;
        proxy_read_timeout 180s;
        proxy_send_timeout 180s;
        client_max_body_size 2m;
    }
}
server { listen 80; server_name course.example.com; return 301 https://$host$request_uri; }
```

Keep port 8080 closed in the firewall. Only 443 (and 80 for the redirect) face
participants.

## 5. First start

```bash
docker compose up --build -d                     # migrations run on start (BP_AUTO_MIGRATE)
docker compose exec app python bp.py seed --state S0 --participants 25
docker compose exec app python bp.py ingest      # index the corpus and packs, with embeddings
docker compose exec app python bp.py readiness --repeat 3
curl -s https://course.example.com/readyz        # database, migrations, state and model gateway
```

- **`seed` issues passwords.** It writes every account's password to
  `/app/exports/participant-credentials.csv` and prints the path. Copy the file off the
  server (`docker compose cp app:/app/exports/participant-credentials.csv .`), hand each
  participant their own row, and give the trainer `chitra`'s. The file is owner-only.
  Later seeds and resets reuse the same passwords. To issue one person a new password,
  run `docker compose exec app python bp.py set-password --user p07`.
- **`readiness` must print `course ready`.** If a check is NOT READY, read its failing
  evidence. Change the model, the prompt or the exercise notes before the course; do not
  run the course as it stands. The report is also shown on `/lab/readiness`.

## 6. Scheduled jobs (host crontab)

```cron
# 00:15 IST daily: export yesterday's billing files to the exports volume
15 0 * * *  cd /opt/bankpolicy && docker compose exec -T app python bp.py usage-export >> /var/log/bp-usage-export.log 2>&1
# 01:00 daily: database backup, kept 30 days
0 1 * * *   cd /opt/bankpolicy && docker compose exec -T db pg_dump -U bankpolicy -Fc bankpolicy > /var/backups/bankpolicy-$(date +\%F).dump && find /var/backups -name 'bankpolicy-*.dump' -mtime +30 -delete
```

Set the cron schedule in the server's timezone, so that the export runs after midnight
in `BP_TIMEZONE`.

`usage-export` writes three files to `/app/exports/usage/` for each day:

- `usage-summary-<day>.csv`: per candidate;
- `usage-calls-<day>.csv`: every call;
- `usage-<day>.sha256`: checksums of the two CSV files.

It refuses to overwrite a day that was already exported, so a file sent to billing
stays as sent. Copy the files to the billing system from the volume.

## 7. The billing ledger

- **Every model call is recorded once**, in its own transaction, at the gateway.
  Retries and failed attempts are included, and failures are billed for what they
  consumed. Each row is attributed to the candidate who started the work.
- **Nothing in the application deletes ledger rows.** `bp seed` and `bp reset` leave
  the ledger alone, and so do upgrades.
- **Tests never touch it.** The test suites refuse to run against the application
  database and create `<database>_test` instead. Even so, do not run the suites on the
  production server.
- **Rows from before go-live:** the server starts with an empty ledger. A database
  copied from a laptop would carry development usage, so start from a fresh volume.
- **Access:** only the operator has database access, through `docker compose exec db`.
  Trainers read usage on `/lab/usage`, and participants see only their own.
- **`SYSTEM` and `USR-198`:** `SYSTEM` rows are re-indexing, and `USR-198` is the
  readiness account. Both are platform overhead, not candidates.

## 8. Course-day runbook

**Before the day:**
- Run `bp readiness --repeat 3` if anything changed since the last run.
- Check the quotas with `bp quota`.
- Have the credentials sheet ready.

**Snapshots for course days and demos:**
- After preparing a healthy state (seeded, indexed, readiness checked), run
  `bp snapshot save course`.
- Between days or after a demo, run `bp snapshot restore course`. It takes about a
  second.
- Snapshots never include the billing ledger (`llm_usage`). Restoring cannot erase or
  duplicate billed usage, and quota overrides are kept.
- Restore refuses a snapshot from an older migration, so save a new one after an
  upgrade.
- Snapshots live in the same database (schemas named `<schema>_snap_<name>`), so the
  nightly `pg_dump` backup includes them.

**Start of day:**
- If the previous cohort's data must go, run
  `docker compose exec app python bp.py reset --state S0 --participants N`.
- A reset keeps the ledger, quota overrides, issued passwords and the trainer's local
  rules.
- **Everyone must sign in again after a reset.** A session carries the role and
  entitlements from sign-in time. Never reset while participants are working.

**During the day:**
- Watch `/lab/usage`. A candidate who hits their quota gets a clear message. Raise
  their limit with `bp quota --user pNN --daily N`.

**End of day:**
- Nothing to do: the export runs from cron.

## 9. Restarts and upgrades

- **Restarting the app container** keeps all data. Sessions stay valid because the
  cookie is signed with `BP_SECRET_KEY`; changing the key signs everyone out.
- **Background jobs** (repeat runner, session replay, isolation probe) run inside the
  app process, so a restart kills them. On start-up they are marked *interrupted*, and
  their page says to start them again. Model calls made before the restart stay billed.
- **To upgrade:** `git pull`, then `docker compose up --build -d`. Migrations apply on
  start.
  - If the corpus changed, re-index with `bp ingest`.
  - If the model, prompts or corpus changed, rerun `bp readiness`.

## 10. Security checklist

- [ ] `BP_ENVIRONMENT=production`, and the app starts (an unsafe setting stops it with
      a logged reason).
- [ ] The secret key and database password are random, and `.env` is `chmod 600`.
- [ ] Only 80/443 are open. 8080 and 5433 are loopback-only (the compose defaults with
      `BP_APP_BIND=127.0.0.1`).
- [ ] The credentials CSV is copied off the server and handed out individually.
- [ ] Daily usage export and database backup are in cron, and a restore has been tried
      once.
- [ ] `bp readiness` printed `course ready` against the production model.

## 11. Not covered yet

- **Capacity and cohort size.** These are to be decided with the server.
  - The app runs each request in a thread pool, so one slow model call does not block
    other users.
  - Throughput is bounded by the model gateway: a single 7B model on one GPU serves a
    handful of concurrent generations.
  - Measure with the repeat runner's concurrency setting before fixing the cohort size.
- **More than 97 participants.** Participant logins `p01`…`p97` are supported. `USR-198`
  and `USR-199` are reserved for the readiness account and the isolation probe.
