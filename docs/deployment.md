# Deployment & Operations Guide — Dellivery NDR Rescue

---

## 1. Public Deployment Topology

* **Architecture:** Single public HTTPS origin on a managed PaaS (e.g., **Render** or **Railway**) hosting:
  1. **Web Service (`FastAPI` + built `React` SPA static assets):** Serves UI (`/`), Ops/Simulator APIs, SSE (`/api/sse/ops`), Webhook (`/api/webhooks/tms`), Health (`/health`), and Evaluation Hooks (`/api/eval/*`).
  2. **Worker Process (or integrated background loop with leader/DB leasing):** Runs incremental NDR poller, `no_reply` reminder/escalation scheduler, pending TMS write reconciler, and eval credential TTL cleanup. *(Running a dedicated worker command sharing the same image & PostgreSQL instance prevents web-request load from delaying scheduled reminders and survives rolling restarts.)*
  3. **Managed PostgreSQL 15+:** Primary persistent store and transactional job/outbox queue.
* **Request Timeout Budget:** Configure PaaS HTTP request timeout `>= 60s` so `/api/eval/conversations/{id}/messages` (standardized `25s` bounded sync retry/reconcile budget, `SYNC_EVAL_TIMEOUT_SECONDS=25`) never hits premature proxy `504` drops. Ensure proxy disables response buffering (`X-Accel-Buffering: no`) for SSE.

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
| `COST_THRESHOLD_INR` | No | `10.0` | Finance alert threshold per rescued shipment. |
| `CORS_ORIGINS` | Yes | `https://<public-domain>` | Strict CORS allowlist. |

---

## 3. Local Development Setup

### Option A: Docker Compose (Recommended)
1. Copy `.env.example` to `.env` and fill `LLM_API_KEY` + generated secrets (`TENANT_HMAC_SECRET`, `KEY_ENCRYPTION_SECRET`, `JWT_SECRET`).
2. Start services: `docker-compose up --build` (boots `postgres`, `backend`, `worker`, `frontend`).
3. Run migrations: `docker-compose exec backend alembic upgrade head`.
4. Provision an explicit sandbox tenant (never auto-created on restart):  
   `docker-compose exec backend python scripts/create_tenant.py --name "dellivery-pilot"`
5. Seed demo roles/brands (local/demo only):  
   `docker-compose exec backend python scripts/seed_demo.py`

### Option B: Native Windows Setup (PowerShell)
1. Install Python `3.12+`, Node.js `20+`, and PostgreSQL `15+` (or run Postgres in Docker).
2. Backend: `cd backend; python -m venv .venv; .\.venv\Scripts\Activate.ps1; pip install -r requirements.txt; alembic upgrade head`
3. Run API & Worker: `uvicorn app.main:app --reload --port 8000` and `python -m app.workers.runner`
4. Frontend: `cd frontend; npm install; npm run dev`

---

## 4. Production Readiness & Post-Deploy Checklist

* **Security Headers & Cookies:** Enforce `Strict-Transport-Security`, `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `HttpOnly` + `SameSite=Lax` + `Secure` cookies with CSRF token checks on state-changing Ops routes.
* **Webhook Registration:** Once public HTTPS URL is live, Admin runs explicit registration (`POST /api/admin/register-webhook` → calls TMS `POST /v1/webhooks {"url": "https://<domain>/api/webhooks/tms"}`) and verifies poller continues running every `60s`.
* **Disabling Eval Hooks Outside Evaluation:** Set `ENABLE_EVAL_HOOKS=false` and redeploy/restart; `POST /api/eval/*` immediately returns `404 Not Found`.
* **Health Checks:** `GET /health` verifies DB connectivity (`SELECT 1`) and worker heartbeat freshness; Admin System Health page tracks TMS reachability, poller lag, queue depth, and pending reconciliations.
* **Day 1 Sandbox Verification:** Run `scripts/probe_tms.py` immediately after creating the first sandbox tenant to log and confirm exact response shapes for `/v1/shipments/{awb}`, `/v1/pincodes/{pincode}`, `/v1/shipments/{awb}/payment-mode`, and `/v1/ndr` pagination order.
