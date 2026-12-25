# Deployment & Operations Guide — Dellivery NDR Rescue

---

## 1. Public Deployment Topology

* **Architecture:** Single public HTTPS origin on a managed PaaS (e.g., **Render** or **Railway**) hosting:
  1. **Web Service (`FastAPI` + built `React` SPA static assets):** Serves UI (`/`), Ops/Simulator APIs, SSE (`/api/sse/ops`), Webhook (`/api/webhooks/tms`), Health (`/health`), and Evaluation Hooks (`/api/eval/*`).
  2. **Worker Process (or integrated background loop with leader/DB leasing):** Runs incremental NDR poller, `no_reply` reminder/escalation scheduler, pending TMS write reconciler, and eval credential TTL cleanup. *(Running a dedicated worker command sharing the same image & PostgreSQL instance prevents web-request load from delaying scheduled reminders and survives rolling restarts.)*
  3. **Managed PostgreSQL 15+:** Primary persistent store and transactional job/outbox queue.
* **Request Timeout Budget:** Configure PaaS HTTP request timeout `>= 60s` so `/api/eval/conversations/{id}/messages` (standardized `25s` bounded sync retry/reconcile budget, `SYNC_EVAL_TIMEOUT_SECONDS=25`) never hits premature proxy `504` drops. Ensure proxy disables response buffering (`X-Accel-Buffering: no`) for SSE.

---

## 1B. Managed PaaS Hosting Comparison & Cost Assessment (Verified Pricing)

| Provider | Web Service | Separate Worker | Managed PostgreSQL | Timeout & SSE Notes | Free-Tier Limitations | Est. Monthly Cost (Always-On Web+Worker+DB) |
|---|---|---|---|---|---|---|
| **Render** | Free ($0: 512 MB, sleeps after 15m idle) / Starter **$7/mo** (512 MB always-on) | Starter **$7/mo** (no free tier for workers) | Free **$0** (expires in **30 days**, 1 GB, no backups) / Basic **$6/mo** + `$0.30/GB` | HTTP timeout up to **100 min**; SSE supported (no buffering + heartbeats) | Free web sleeps after 15m (~50s cold start); Free DB hard-deletes after 30d; no free workers | **~$20/mo** (`$7 + $7 + $6+`), *recommended for reliable separate worker* |
| **Railway (Hobby)** | Metered (`~$10/GB-mo` RAM, `~$20/vCPU-mo`); no sleep | Independent always-on service in same project | Persistent volume Postgres (`$0.15/GB-mo` storage + active RAM/CPU) | **15 min** max SSE duration; drops after **5 min** silent idle (UI auto-reconnects) | **$5/mo minimum** + credit card required (includes `$5` usage credit; overage billed) | **~$5–$18/mo** depending on allocated RAM across 3 services |
| **Fly.io** | `shared-cpu-1x` 256 MB ~**$2.19/30d** | Second Machine ~**$2.19/30d** | Developer MPG **$4/mo** (HA primary+standby, 20 conns, **pauses after 15m idle**) | Supports long-lived HTTP/SSE; no 15m idle sleep on paid/card machines | `$5/mo` Free credit requires card; exceeding `$5` switches to Developer plan & bills from $0 | **~$8.38+/mo** (plus Developer overage above `$5` credit) |
| **Koyeb** | 1 free instance (`0.1 vCPU`, 512 MB, sleeps after 1h idle) | Counts against 1 free instance limit | Free PG capped at **5 active compute hrs/mo**, sleeps after 5m idle | ~60s standard reverse proxy timeout | 5 hrs/mo DB compute makes 60s background polling unviable on free tier | Paid upgrade required (`Pro`/compute plans) |
| **DigitalOcean App Platform** | `apps-s-1vcpu-0.5gb` (512 MB): **$5/mo** | `apps-s-1vcpu-0.5gb` (512 MB): **$5/mo** | Dev DB add-on **$7/mo** (512 MB); Standalone Managed PG **$15/mo** | Standard App Platform HTTP proxy; 50 GiB transfer included (`$0.02/GiB` overage) | No free tier for containers + managed PostgreSQL | **$17/mo** (dev DB) – **$25/mo** (managed PG) |

> **Cost-Reduction Option (Combined Web + Worker vs. Separate Worker):** If a separate worker tier (`+$5–$7/mo`) exceeds budget, an always-on single container (`Render Starter $7/mo` or `Railway Hobby $5/mo` base) could supervise both `uvicorn` and `app.workers.runner` because coordination already uses PostgreSQL row locks (`FOR UPDATE SKIP LOCKED`) and `SELECT clock_timestamp()`. **Never** rely on an auto-sleeping free web service for background polling or `no_reply` escalation timers, as 15-minute idle spin-down stops scheduled jobs and misses 30-minute SLA windows. **No paid resources or subscriptions have been created without explicit approval.**

---

## 2. Environment Variables & Secrets

All secrets are injected via the hosting platform's secret manager (or local `.env` excluded by `.gitignore`). **Never commit real keys to GitHub.**

| Variable | Required | Default / Example | Description |
|---|---|---|---|
| `DATABASE_URL` | Yes | `postgresql+asyncpg://...` | PostgreSQL connection string. |
| `TMS_BASE_URL` | Yes | `https://d2fx6o52qv8n2b.cloudfront.net` | Dellivery TMS base URL. |
| `TMS_API_KEY` | Pilot/Demo | *(secret)* | Default Ops Console tenant TMS Bearer key (optional if provisioned via Admin UI/CLI). |
| `TENANT_HMAC_SECRET` | Yes | *(32+ byte random hex)* | Server secret for HMAC-SHA256 key-to-tenant lookup. |
| `KEY_ENCRYPTION_SECRET` | Yes | *(Fernet 32-byte key)* | Encrypts stored TMS API keys, raw customer messages, addresses, and sensitive TMS write/response payloads at rest (in addition to PaaS DB disk/TLS encryption). |
| `JWT_SECRET` | Yes | *(32+ byte random hex)* | Signs Ops/Simulator session tokens. |
| `LLM_PROVIDER` | Yes | `gemini` \| `openai` | Active LLM provider adapter (selected after Day 2 benchmark). |
| `LLM_MODEL` | Yes | *(benchmarked model)* | Compact multilingual JSON-mode model ID. |
| `LLM_API_KEY` | Yes | *(secret)* | Provider API key. |
| `ENABLE_EVAL_HOOKS` | Yes | `true` (eval env) / `false` (prod) | Enables/disables `/api/eval/*` routes. |
| `DEMO_AUTH_ENABLED` | Yes | `true` (demo) / `false` (prod) | Enables 1-click demo role switcher; **must be `false` in public prod**. |
| `POLL_INTERVAL_SECONDS` | No | `60` | Incremental NDR polling interval. |
| `POLL_PAGES_PER_TICK` | No | `3` | Max pages fetched per incremental poll tick (`<= 3` low-priority req/min steady state). |
| `FULL_RECONCILE_INTERVAL_MINUTES` | No | `30` | Interval for full paginated NDR sweep across open cases. |
| `TMS_RPM_CEILING` | No | `25` | Shared Web+Worker per-key operating ceiling (`<= 30` hard cap, coordinated in PostgreSQL). |
| `HIGH_PRIORITY_RESERVE_RPM` | No | `10` | Reserved capacity for interactive customer/evaluator/reconcile traffic. |
| `LOW_PRIORITY_MAX_RPM` | No | `15` | Hard ceiling for background polling & periodic full reconciliation sweeps. |
| `NO_REPLY_REMINDER_MINUTES` | No | `30` | Delay before sending single reminder (use e.g. `0.5` in accelerated demo mode). |
| `NO_REPLY_ESCALATE_MINUTES` | No | `60` | Delay after reminder before escalating to Ops. |
| `SYNC_EVAL_TIMEOUT_SECONDS` | No | `25` | Max sync retry/reconcile wall-clock budget for `/api/eval/{id}/messages`. |
| `EVAL_CREDENTIAL_TTL_HOURS` | No | `24` | Auto-expiry window for temporary eval tenant credentials. |
| `ACTIVE_RETENTION_DAYS` | No | `30` | Configurable active retention proposal (pending Legal approval). |
| `ARCHIVE_RETENTION_DAYS` | No | `90` | Configurable archive retention proposal (pending Legal approval). |
| `WA_SESSION_COST_INR` | No | `0.15` | Configurable projected WhatsApp utility conversation cost for unit economics. |
| `OTHER_OPS_COST_PER_RESCUE_INR` | No | `0.0` | Configurable additional per-rescue operational cost override. |
| `COST_THRESHOLD_INR` | No | `10.0` | Finance alert threshold per rescued shipment. |
| `CORS_ORIGINS` | Yes | `https://<public-domain>` | Strict CORS allowlist. |

> **CI & Verification Status:** Automated GitHub Actions verification ([.github/workflows/ci.yml](file:///d:/codes/accio/.github/workflows/ci.yml)) builds the Docker image, validates `docker compose config --quiet`, runs mocked-TMS backend tests + 300-conversation evaluation against PostgreSQL 16, and runs Vitest + Vite frontend builds on every push to `main`. Public PaaS provisioning awaits hosting/billing authorization.

---

## 3. Local Development Setup

### Option A: Docker Compose (Recommended)
1. Copy `.env.example` to `.env` and fill generated secrets (`TENANT_HMAC_SECRET`, `KEY_ENCRYPTION_SECRET`, `JWT_SECRET`). Optionally set `LLM_API_KEY` if benchmarking external LLMs.
2. Start services: `docker compose up --build -d` (boots `postgres` on host port `POSTGRES_HOST_PORT=5434`, `web` running `alembic upgrade head && uvicorn app.main:app --host 0.0.0.0 --port 8000`, and separate `worker` running `python -m app.workers.runner` from the same multi-stage `Dockerfile`).
3. Provision sandbox tenant & demo/bootstrap accounts (never auto-created on restart; set `SEED_OPS_HEAD_PASSWORD`, `SEED_AGENT_PASSWORD`, `SEED_ADMIN_PASSWORD` when `DEMO_AUTH_ENABLED=false`):
   `docker compose exec web python /app/scripts/seed_demo.py --poll-pages 1 --max-ndrs 50`

### Option B: Native Windows Setup (PowerShell)
1. Install Python `3.12+`, Node.js `20+`, and PostgreSQL `15+` (preserve local PG port `5433` if already configured).
2. Frontend build: `cd frontend; npm install; npm run build`
3. Backend setup: `cd ..\backend; python -m venv .venv; .\.venv\Scripts\Activate.ps1; pip install -r requirements.txt; alembic upgrade head`
4. Run API & Worker: `uvicorn app.main:app --host 0.0.0.0 --port 8000` and `python -m app.workers.runner`

---

## 4. Production Readiness & Post-Deploy Checklist

* **Managed PaaS (`render.yaml`):** Blueprint configures **strictly free-tier resources** with zero paid background workers: `accio-ndr-db` (`plan: free` PostgreSQL) and a single `dellivery-ndr-rescue-web` Docker Web Service (`plan: free`, `ENABLE_EMBEDDED_WORKER=true`, `ENABLE_EVAL_HOOKS=true`, `DEMO_AUTH_ENABLED=false`). Leave Render's **Docker Command** field **empty** (`render.yaml` sets no `dockerCommand` override) so Docker runs `Dockerfile`'s `CMD ["/app/backend/start-web.sh"]` cleanly (`cd /app/backend`, `alembic upgrade head`, `exec uvicorn app.main:app --host 0.0.0.0 --port "${PORT:-10000}"`). Inside the container, FastAPI launches `WorkerRunner.run_loop` in its lifespan alongside `uvicorn`, sharing PostgreSQL `FOR UPDATE SKIP LOCKED` job leasing, advisory-locked poll slots, and `SharedPostgresRateLimiter` (`25 RPM` ceiling). Note that Render Free web services spin down after **15 minutes of zero inbound HTTP traffic** (~50s cold start on next request): while awake, all polling, reminders, reconciliations, and cleanup run normally; while sleeping, background ticks pause and resume immediately on wake without duplicate execution. `DATABASE_URL` normalizes `postgres://` / `postgresql://` and `?sslmode=require` automatically for `asyncpg` and Alembic.
* **Security Headers & Cookies:** FastAPI middleware enforces `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: strict-origin-when-cross-origin`, and `Strict-Transport-Security` on HTTPS (`X-Forwarded-Proto: https`). `HttpOnly` + `SameSite=Lax` + `Secure` (HTTPS) cookies pair with CSRF token verification on state-changing Ops routes, and `GET /api/auth/config` hides the demo role switcher automatically when `DEMO_AUTH_ENABLED=false`.
* **Webhook Registration:** Once public HTTPS URL is live, Admin runs explicit registration (`POST /api/admin/register-webhook` → calls TMS `POST /v1/webhooks {"url": "https://<domain>/api/webhooks/tms"}`) and verifies poller continues running every `60s`.
* **Disabling Eval Hooks Outside Evaluation:** Set `ENABLE_EVAL_HOOKS=false` and redeploy/restart; `POST /api/eval/*` immediately returns `404 Not Found`.
* **Health Checks:** `GET /health` verifies DB connectivity (`SELECT 1`); Admin System Health tracks live TMS reachability, circuit breaker state, shared RPM headroom, worker heartbeat, poller lag, queue depths, and LLM provider status.

---

## 5. Final Five-Scenario Executive Walkthrough & Demo Script

1. **Scenario 1 — Autonomous Ingestion & Contact SLA:** Show live sandbox NDR ingestion via `WorkerRunner` (`60s` poller) and `/api/webhooks/tms` wake-up verification, `(tenant_id, ndr_id)` deduplication, automatic localized opening outreach, 30-min SLA timer tracking, and live appearance via SSE (`Ops Console`).
2. **Scenario 2 — Multilingual Rescue & Validation:** Run Hinglish/Tamil chat in the WhatsApp-style Simulator; reject malformed 5-digit pincodes locally (`0` TMS quota used) and unserviceable 6-digit pincodes via `GET /v1/pincodes/{pincode}`; confirm valid serviceable address update & COD-to-prepaid link (`PREPAID_PENDING`, real TMS `payment_link` returned without claiming settlement).
3. **Scenario 3 — Safety Guardrails (`STOP`, Discounts, Abuse, Silence):** Trigger `STOP` (immediate local `opt_outs` block + TMS `/opt-out` retry on `500`), verify discount demands never promise refunds/discounts, abusive turns close politely and escalate, and `no_reply` fires 1 reminder + escalates (never auto-RTO).
4. **Scenario 4 — Human Takeover & Policy-Guarded Manual Actions:** Click **Take Over** on an active/escalated case, show AI pause + cancelled pending jobs + `Reveal Phone` audit + operator reply + policy-guarded manual Reattempt (`non-Sunday`, `today..+3` IST) + audited `timeline_events`.
5. **Scenario 5 — Business Metrics & Reliability:** Inspect **Metrics & Cost** (`Operations Head`) separating `total_ndrs` from `unique_shipments`, `simulated` telemetry from real BSP delivery, provisional `31%` baseline caveat, per-brand breakdown across all 10 brands, and `₹0.15`/rescue projected unit economics + lost-response `GET` reconciliation without duplicate bookings.
