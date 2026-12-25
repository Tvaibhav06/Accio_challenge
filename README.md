# Dellivery NDR Rescue

An operational, multilingual AI + human-in-the-loop Non-Delivery Report (NDR) recovery platform built for **India AI Open (Round 2 — FDE Track)**. Automatically contacts COD customers within 30 minutes of a failed delivery attempt across **English, Roman Hinglish, Devanagari Hindi, and Tamil script**, resolves delivery issues with deterministic policy validation, reconciles unreliable TMS writes without duplicate bookings, and gives last-mile operations full live visibility and safe human takeover.

---

## 1. Business Problem

- ~18% of Cash-on-Delivery (COD) shipments for Dellivery's ~2,000 D2C brands fail on first attempt, creating an NDR (`CUSTOMER_NOT_REACHABLE`, `ADDRESS_ISSUE`, `FUTURE_DELIVERY_REQUESTED`, `CUSTOMER_REFUSED`, `COD_NOT_READY`).
- Every shipment that falls into Return to Origin (RTO) costs brands roughly **₹150–₹200** in two-way freight.
- Manual spreadsheet-based calling reaches ~35% of customers, frequently after couriers have already marked orders for return.

---

## 2. Architecture & Design Trade-offs

```text
  TMS Sandbox (30 RPM hard cap, flaky 5xx, dropped write responses)
        │                          ▲
        │ Polling (60s) +          │ Idempotent Outbox + GET-Before-Retry
        │ Webhook Wake-Up          │ Shared PG Rate Limiter (25 RPM ceiling)
        ▼                          │
  ┌──────────────────────────────────────────────────────────────────┐
  │ FastAPI Web Service + React SPA (Single HTTPS Origin)            │
  │  • /api/eval/*   (Sync 25s evaluation harness endpoints)         │
  │  • /api/ops/*    (RBAC queue, Takeover, Policy Manual Actions)   │
  │  • /api/simulator/* (WhatsApp-style Simulator UI on shared core) │
  │  • /api/sse/ops  (Real-time SSE + 4s polling fallback)           │
  └───────────────▲──────────────────────────────────▲───────────────┘
                  │ PostgreSQL 14-table Store        │ LISTEN / NOTIFY
                  │ + FOR UPDATE SKIP LOCKED         │ ('ops_events')
  ┌───────────────▼──────────────────────────────────▼───────────────┐
  │ Standalone Worker Process (`python -m app.workers.runner`)       │
  │  • Incremental Poller & Periodic Full Reconciliation Sweep       │
  │  • 30m No-Reply Single Reminder & +60m Escalation Scheduler      │
  │  • Pending Write Reconciler & Fail-Closed Opt-Out Sync Retries   │
  └──────────────────────────────────────────────────────────────────┘
```

### Core Engineering Decisions
- **Deterministic State Machine + Policy Engine around LLM:** The LLM never executes TMS writes directly. Local Python extractors detect `STOP`, abuse, discount demands, IST dates (rejecting Sundays and `>+3` days), and extract Indian address components locally so **zero raw phone numbers, addresses, or pincodes leave the backend to external LLMs**.
- **Lost-Response Write Safety:** Every operational write acquires an atomic `tms_write_attempts` claim (with a partial unique active-write index per `(tenant_id, shipment_id)` and stable `Idempotency-Key`), releases DB locks before network I/O, queries `GET /v1/shipments/{awb}` before retrying after timeouts/`5xx`, and hands unresolved writes to background `reconcile_write`.
- **Fail-Closed `STOP`:** Local `opt_outs` persistence and outbound blocks commit *before* calling TMS `/opt-out`, even under human takeover; if TMS returns `5xx`, the worker safely retries sync without permitting another outbound message.
- **Cross-Process Worker & SSE without Extra Brokers:** Web and Worker coordinate per-key TMS quotas via `tenant_credentials` (`SELECT clock_timestamp()` + `FOR UPDATE`), lease jobs via `scheduled_jobs` (`FOR UPDATE SKIP LOCKED`), and replicate real-time UI updates via PostgreSQL `LISTEN/NOTIFY` (`ops_events`).

---

## 3. Tech Stack

- **Backend:** Python 3.12, FastAPI, Pydantic v2, SQLAlchemy 2.x (asyncpg / psycopg3), Alembic, HTTPX, PyJWT, cryptography (Fernet), structlog.
- **Database:** PostgreSQL (14 normalized tables, database-backed job/outbox queues).
- **Frontend:** React 18, TypeScript, Vite, Tailwind CSS (Light + Pure-Black High-Contrast Dark Mode), Lucide Icons.
- **Verification:** Pytest (`pytest-asyncio`), Vitest + React Testing Library, Playwright (headless Chromium), isolated `/eval` harness.

---

## 4. Deployment & Access Status

- **Public GitHub Repository:** [https://github.com/Tvaibhav06/Accio_challenge](https://github.com/Tvaibhav06/Accio_challenge)
- **GitHub Actions CI & Docker Verification:** [.github/workflows/ci.yml](file:///d:/codes/accio/.github/workflows/ci.yml) (builds multi-stage `Dockerfile`, validates `docker compose config --quiet`, runs mocked-TMS pytest + 300-conversation eval against PostgreSQL 16, and runs frontend Vitest + Vite production build)
- **Public HTTPS Deployment URL:** *Pending cloud PaaS account setup & billing authorization* — see the provider cost comparison and runbook in [Deployment Guide](file:///d:/codes/accio/docs/deployment.md) and [render.yaml](file:///d:/codes/accio/render.yaml). Locally verified end-to-end on `http://127.0.0.1:8000/`.
- **Health Check Endpoint:** `GET /health` → `{"ok": true, "database": "connected", "enable_eval_hooks": true}`

---

## 5. Mandatory Evaluation Endpoints

Enabled when `ENABLE_EVAL_HOOKS=true` (set `ENABLE_EVAL_HOOKS=false` after evaluation to return `404`):

- `POST /api/eval/conversations` — Accepts `{"awb": "...", "tms_api_key": "..."}`; resolves persistent `tenant_id` via HMAC-SHA256, verifies shipment via TMS, opens NDR conversation, returns `{"conversation_id": "<uuid>", "messages": [{"text": "..."}]}`.
- `POST /api/eval/conversations/{conversation_id}/messages` — Accepts `{"text": "..."}`; runs the full production conversation engine + synchronous `25s`-bounded TMS write-back/reconciliation, returning `{"messages": [{"text": "..."}]}`.

Full API documentation: [docs/API.md](file:///d:/codes/accio/docs/API.md).

---

## 6. Setup & Running

### Option A: Docker Compose (Recommended Reproducible Stack)
1. Copy `.env.example` to `.env` and set strong random values for `TENANT_HMAC_SECRET`, `KEY_ENCRYPTION_SECRET` (Fernet base64 32-byte key), and `JWT_SECRET`.
2. Start PostgreSQL, Web (`uvicorn`), and Background Worker (`python -m app.workers.runner`):
   ```powershell
   docker compose up --build -d
   ```
   *(Uses host port `POSTGRES_HOST_PORT=5434` by default so it does not conflict with host PostgreSQL on `5432` or `5433`.)*
3. Provision a sandbox tenant and seed users:
   ```powershell
   docker compose exec web python /app/scripts/seed_demo.py --poll-pages 1 --max-ndrs 50
   ```
4. Open `http://localhost:8000`.

### Option B: Native Windows PowerShell Setup
1. **Prerequisites:** Python 3.12+, Node.js 20+, PostgreSQL 15+ (e.g., port `5433`, database `accio_ndr`).
2. **Build Frontend:**
   ```powershell
   Set-Location frontend
   npm install
   npm run build
   ```
3. **Migrate & Seed Backend:**
   ```powershell
   Set-Location ..\backend
   pip install -r requirements.txt
   $env:DATABASE_URL = 'postgresql+asyncpg://postgres:postgres@127.0.0.1:5433/accio_ndr'
   alembic upgrade head
   python ..\scripts\seed_demo.py --poll-pages 1 --max-ndrs 50
   ```
4. **Start Web & Worker (two terminals):**
   ```powershell
   # Terminal 1 (Web + React SPA)
   uvicorn app.main:app --host 0.0.0.0 --port 8000

   # Terminal 2 (Background Worker)
   python -m app.workers.runner
   ```

---

## 7. Environment Variables & Access Security

Key variables in [.env.example](file:///d:/codes/accio/.env.example):
- `DATABASE_URL`: PostgreSQL URL (`postgres://` / `postgresql://` / `postgresql+asyncpg://` supported automatically).
- `TMS_BASE_URL`, `TMS_API_KEY`: Dellivery TMS Sandbox URL and optional default tenant Bearer key.
- `TENANT_HMAC_SECRET`, `KEY_ENCRYPTION_SECRET`, `JWT_SECRET`: Required server cryptographic secrets.
- `LLM_PROVIDER`, `LLM_MODEL`, `LLM_API_KEY`: Defaults to `local` / `deterministic-v1` (supports `gemini` and `openai`).
- `ENABLE_EVAL_HOOKS`: Set `true` for evaluator access (`false` disables `/api/eval/*`).
- `DEMO_AUTH_ENABLED`: Set `true` locally for 1-click demo role switching; **set `false` in public deployments** and supply `SEED_OPS_HEAD_PASSWORD`, `SEED_AGENT_PASSWORD`, `SEED_ADMIN_PASSWORD` during seeding.
- `POLL_INTERVAL_SECONDS=60`, `TMS_RPM_CEILING=25`, `SYNC_EVAL_TIMEOUT_SECONDS=25`, `COST_THRESHOLD_INR=10.0`, `CORS_ORIGINS`.

---

## 8. Evaluation, Tests & Verified Results

*(All checks below were run locally against PostgreSQL 18 on port `5433` and mock/live TMS transports; see [docs/evaluation.md](file:///d:/codes/accio/docs/evaluation.md).)*

- **Backend Suite (`python -m pytest -v`):**
  - Foundation, 14-table schema, TMS resilience (`500`/`429`/lost-response/claims), multi-process rate limiter, multilingual Day 2 engine, live TMS sandbox E2E, Day 3 RBAC/SSE, and **20 Day 4 fault-injection + security + cross-process worker/SSE scenarios** (`27/27` passing via `python -m pytest -v`).
- **300-Conversation Evaluation (`python eval/harness/run_eval.py --provider local --model deterministic-v1`):**
  - `300/300` passed (`100.0%` outcome, field, and language/script parity across `en`, `hinglish`, `hi`, `ta`, `0` PII leaks, `0` forbidden promises, `₹0.15` projected WA cost per rescue across 183 rescued shipments).
  - **External LLM Benchmark Status:** Pending real `LLM_API_KEY` credentials (Gemini & OpenAI adapters implemented and verified via mock HTTPX transports; zero external numbers fabricated).
- **Frontend Tests & E2E:** `4/4` Vitest UI integration tests (`npm run test`), TypeScript/Vite production build (`npm run build`), and headless Chromium Playwright E2E verified locally.

---

## 9. Known Limitations & Clear Distinctions

- **Simulated vs. Live WhatsApp Delivery:** Customer Chat Simulator delivery ticks (`delivered`, `sim`) are **simulated** UI states (`delivery_telemetry_source = "simulated"`); real WhatsApp Business API / Twilio BSP webhooks are deferred to P3.
- **Prepaid Link vs. Settlement:** `POST /v1/shipments/{awb}/payment-mode` converts payment mode to `PREPAID_PENDING` and returns the TMS payment link; live settlement confirmation is deferred to P3.
- **Scheduled Reattempt vs. Delivery Completion:** Rescued metrics count confirmed TMS rescue write-backs (`reattempt`, `address_update`, `payment_mode`), while final physical courier delivery remains `Awaiting delivery` unless updated by TMS.
- **Provisional Baselines & Counterfactual Economics:** The client's `31%` RTO baseline is flagged `baseline_verified: false`; `₹150–₹200` avoided RTO freight is an explicit counterfactual estimate per rescued shipment.
- **Brand Settings UI (`P2`):** Backend `/api/brand-configs` APIs exist; the dedicated React Brand Settings editor is deferred.

---

## 10. Documentation Index

- [docs/discovery.md](file:///d:/codes/accio/docs/discovery.md) — 2-page client problem & scope discovery summary
- [docs/PRD.md](file:///d:/codes/accio/docs/PRD.md) — Complete Product Requirements Document
- [docs/architecture.md](file:///d:/codes/accio/docs/architecture.md) — System & cross-process architecture
- [docs/API.md](file:///d:/codes/accio/docs/API.md) — Auth, Eval, Ops, Simulator, Webhook & Admin contracts
- [docs/evaluation.md](file:///d:/codes/accio/docs/evaluation.md) — 300-conversation rubric, fault-injection & test results
- [docs/deployment.md](file:///d:/codes/accio/docs/deployment.md) — Docker, Windows & PaaS deployment runbook
