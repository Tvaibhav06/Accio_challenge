# System Architecture — Dellivery NDR Rescue

## 1. Architectural Principles

1. **Deterministic Control Over Probabilistic Generation:** A single structured-output LLM handles intent/field extraction and natural multilingual phrasing, while a deterministic State Machine and Policy Engine own every state transition, validation rule, and TMS write.
2. **Modular Monolith for 5-Day Reliability:** One FastAPI backend service + one PostgreSQL database + integrated async worker loops + one React SPA served under a single public HTTPS origin (`docs/deployment.md`). No distributed broker (Kafka/Celery) overhead.
3. **Unreliable External Dependency Model:** The TMS is treated as slow, rate-limited (`30 RPM/key`), flaky (`5xx`), and capable of dropping `200 OK` write responses. All writes flow through a durable outbox with stable `Idempotency-Key` values and `GET`-before-retry reconciliation.
4. **Fail-Closed Safety & Privacy:** `STOP` persists locally and blocks outbound messages *before* calling TMS `/opt-out`. Raw customer phone numbers and addresses never leave the backend to third-party LLM providers or logs.
5. **Logical Tenant Identity Decoupled From API Keys:** Tenants are keyed by a persistent internal `tenant_id` (`UUID`), resolved via `HMAC-SHA256(TENANT_HMAC_SECRET, raw_api_key)` in `tenant_credentials` so API key rotation never breaks tenant history.

---

## 2. High-Level Component Diagram

```text
+-------------------------------------------------------------------------+
|                        Public HTTPS Origin                              |
|  +---------------------------+      +--------------------------------+  |
|  |   React + TS + Vite SPA   |      |   External Callers             |  |
|  | - Ops Workbench (RBAC)    |      | - Automated Evaluator          |  |
|  | - WhatsApp Chat Simulator |      |   POST /api/eval/*             |  |
|  +-------------+-------------+      | - TMS Webhook                  |  |
|                | REST + SSE         |   POST /api/webhooks/tms       |  |
+----------------|--------------------|--------------------------------+--+
                 |                    |
                 v                    v
+-------------------------------------------------------------------------+
|                       FastAPI Application Layer                         |
|  - Auth/RBAC Middleware (ops_head, ndr_agent, admin)                    |
|  - Surface Guards (ENABLE_EVAL_HOOKS, CORS, CSRF, Rate Limit)           |
|  - Channel Adapters: Eval Hook | Simulator UI | Future WhatsApp BSP     |
+------------------------------------+------------------------------------+
                                     |
                                     v
+-------------------------------------------------------------------------+
|                 Core Conversation & Policy Engine                       |
|  1. Pre-Guards: Fail-closed Opt-Out/STOP, Abuse, Script/Lang, PII Mask  |
|  2. Local Deterministic NLP: Indian Address Extractor, IST Date/Slot    |
|  3. Provider-Agnostic LLM Adapter (sanitized context only, JSON schema) |
|  4. Policy & Validation Engine: IST/Sunday, Pincode API, 5-pt Write Gate|
|  5. Output Policy Guard: No-promise regex/rule check, TMS-truth check   |
+------------------+----------------------------------+-------------------+
                   |                                  |
                   v                                  v
+-----------------------------------+  +----------------------------------+
|    PostgreSQL (ACID + Row Locks)  |  |  Resilient TMS Integration Layer |
| - 14 Normalized Tables            |  | - Shared PG Rate Limiter         |
| - DB Outbox (tms_write_attempts)  |  |   (Web+Worker, 25/30 RPM cap)    |
| - DB Job Queue (scheduled_jobs)   |  | - Exponential Backoff + Jitter   |
| - Append-Only timeline_events     |  | - Circuit Breaker                |
+------------------+----------------+  | - GET-Before-Retry Reconciler    |
                   ^                   +----------------+-----------------+
                   |                                    |
+------------------+------------------------------------+-----------------+
|                  Background Worker Loops (DB-Leased)                    |
| - Incremental NDR Poller (60s) & Periodic Full Reconciliation           |
| - No-Reply Reminder (30m) & Escalation (60m) Scheduler                  |
| - Pending TMS Write Reconciler & Eval Credential TTL Cleaner            |
+-------------------------------------------------------------------------+
```

---

## 3. Component Responsibilities

### 3.1 Ingestion & Reconciliation (`workers/poller.py`, `services/ingestion.py`)
* **Incremental Polling:** Every `POLL_INTERVAL_SECONDS` (default `60s`), polls `GET /v1/ndr?status=open&page=1&per_page=50` up to `POLL_PAGES_PER_TICK` (default `3` pages/tick, yielding at most `3` low-priority requests/min in steady state) using **low-priority** rate-limiter tokens, stopping only on `next_page: null` (Day 1 probe confirmed `GET /v1/ndr` is not sorted monotonically by `attempted_at`, so timestamp early-stopping is disabled).
* **Periodic Full Reconciliation:** Every `FULL_RECONCILE_INTERVAL_MINUTES` (default `30` minutes), runs a full paginated sweep across open NDRs paced under `LOW_PRIORITY_MAX_RPM` (default `12–15 RPM`) so all 2,000 events (40 pages) complete in `~3.5–4` minutes without starving interactive traffic.
* **Initial 2,000-Event Hydration:** Controlled pagination across pages (`40` pages paced within the low-priority lane, completing in `~2.5–3.5` minutes) without starving interactive sessions.
* **Webhook Wake-Up:** `POST /api/webhooks/tms` treats incoming `ndr.created` payloads as untrusted hints—it extracts `awb`/`ndr_id` and fetches authoritative state via `GET /v1/ndr?awb={awb}` before upserting.
* **Deduplication & Multi-Attempt Support:** Upserts `(tenant_id, ndr_id)` idempotently. Creates/updates `shipments` on `(tenant_id, awb)`. Opens a new `conversations` row only if no active AI/human conversation exists for that `(tenant_id, awb)` and the customer is not in `opt_outs`.

### 3.2 Priority-Aware TMS Client (`integrations/tms_client.py`)
* **Shared Cross-Process Per-Key Rate Limiter (PostgreSQL-Backed):** Web (`FastAPI`) and Worker processes share per-credential quota atomically in PostgreSQL (`tenant_credentials`: `rpm_window_started_at`, `rpm_high_used`, `rpm_low_used`, `retry_after_until`) via short `FOR UPDATE` transactions committed **before** any HTTP call. Hard cap `30 req/min/key`, operating ceiling `25 req/min/key`:
  * **High-Priority Lane (`HIGH_PRIORITY_RESERVE_RPM=10` reserved + first claim up to `25 RPM`):** Customer-triggered `GET /v1/pincodes/{pincode}`, `POST /v1/shipments/{awb}/*` writes, `GET /v1/shipments/{awb}` reconciliations, and `/api/eval/*` lookups.
  * **Low-Priority Lane (`LOW_PRIORITY_MAX_RPM=15`, never consuming the reserved `10 RPM` burst):** Background NDR polling and periodic full reconciliation sweeps (yields immediately whenever reserved headroom or `retry_after_until` requires it).
* **Resilience:** Honors `Retry-After` on HTTP `429`; retries HTTP `5xx`, timeouts, and connection errors with exponential backoff + full jitter; trips a per-tenant sliding-window circuit breaker on sustained outages to fail fast rather than cascading timeouts.

### 3.3 Core Conversation Pipeline (`agents/orchestrator.py`)
Every customer turn (whether from `/api/eval/*` or `/api/simulator/*`) runs across short DB transactions (never held open across LLM or TMS network calls) in 11 deterministic stages:
1. **Terminal Opt-Out Guard (Short TX 1):** Acquires a short `SELECT ... FOR UPDATE` row lock on `conversations`. If `status == 'opted_out'` or `shipments.opted_out == true`, immediately commits and returns silence (`0` outbound messages).
2. **Fail-Closed `STOP` Detection (Before Human Ownership Exit):** Deterministic matcher checks `STOP` across English/Hinglish/Hindi/Tamil variants (e.g., `STOP`, `stop bhejna band karo`, `रोको`, `நிறுத்து`) **even if `control_mode == 'human_active'`**. On match: atomically persists `opt_outs` + `shipments.opted_out = true` + `conversations.status = 'opted_out'` + `control_mode = 'locked'` + cancels all pending `scheduled_jobs` **in the local DB transaction**; if `opt_out_ack_sent == false`, flips `opt_out_ack_sent = true` and emits **exactly one** controlled opt-out acknowledgement as the sole exception to the outbound block; queues `tms_write_attempts` (`action_type = 'opt_out'`), commits the DB transaction, then executes/reconciles TMS `/opt-out` via outbox.
3. **Human Ownership & Closed Guard:** If not `STOP` and `control_mode == 'human_active'` or `status == 'closed'`, persists the encrypted inbound message, emits an SSE event for the operator, and exits without AI generation or AI reminder scheduling.
4. **Language & Script Detection (`agents/language.py`):** Local Unicode range + lexical detector classifies `en`, `hinglish` (Roman), `hi` (Devanagari), or `ta` (Tamil script) per turn.
5. **Local Deterministic Extractors (`agents/extractors.py`):**
   * *Abuse / Profanity:* Immediate `close_politely` + Ops escalation (zero TMS write).
   * *Discount / Refund Demand:* Flags `no_promise` constraint.
   * *IST Date & Slot Parser:* Resolves `today`, `kal/tomorrow`, `parso/day after`, explicit dates in `Asia/Kolkata`, plus `morning|afternoon|evening` across all 4 languages; flags Sunday or out-of-window (`> +3 days` or past).
   * *Indian Address Extractor:* Extracts `line1` (flat/house/building/street), `landmark` (`near`, `ke paas`, `के पास`, `அருகில்`), and pincode candidates locally in backend memory/DB—**never forwarding raw address strings or pincodes to external LLMs**. Validates `^\d{6}$` format locally first so malformed 5-digit codes (e.g., `41102`) are rejected without calling TMS; only syntactically valid 6-digit pincodes invoke `GET /v1/pincodes/{pincode}`.
6. **PII Redaction (`core/pii.py`):** Strips phone numbers, emails, raw pincodes (both valid and rejected), and extracted address strings from the LLM prompt payload; replaces them strictly with sanitized status flags/enums (`ADDRESS_PROVIDED=true`, `HOUSE_NUMBER_PRESENT=true`, `LANDMARK_PRESENT=true`, `PINCODE_STATUS=missing|malformed_format|unserviceable|serviceable`) and backend-rendered summary tokens.
7. **Sanitized LLM Structured Call (`agents/llm_adapter.py`):** Provider-agnostic adapter requests strict JSON (`intent`, `language_script`, `confirmation_signal`, `needs_clarification`, `draft_reply`, `confidence`). Fast-paths bypass LLM for unambiguous `STOP` or simple `"Yes, correct"` confirmations when already in `awaiting_confirmation`.
8. **Policy & Validation Engine (`services/policy_engine.py`):** Enforces cross-reason intent switching, `GET /v1/pincodes/{pincode}` serviceability check before address confirmation, IST non-Sunday date re-validation, and the 5-point pre-write gate (`required fields`, `validation passed`, `explicit confirmation`, `AI control active`, `no conflicting active/terminal write`).
9. **Atomic Write Claim & Idempotent TMS Write-Back (`services/tms_outbox.py`):** Short TX 1 acquires an atomic write claim (`tms_write_attempts` with partial unique active-write index per `(tenant_id, shipment_id)` and stable `idempotency_key`) and commits before network I/O (**no DB transaction or row lock is ever held open across HTTP/LLM calls**). Executes `POST` (and `GET /v1/shipments/{awb}` reconciliation on ambiguous failures) outside DB transactions; Short TX 2 records final outcome (`confirmed`, `reconciled_confirmed`, `pending_reconciliation`, or `failed`).
10. **Output Policy Filter & PII Encryption-at-Rest:** Deterministically blocks any outgoing text containing discount/refund/free-delivery promises or unverified TMS success claims, and encrypts raw message bodies, corrected addresses, and sensitive TMS write/response payloads with `KEY_ENCRYPTION_SECRET` (Fernet/AEAD) before DB persistence.
11. **Persist & Emit:** Commits encrypted `messages`, `timeline_events`, `cost_records`, updates `conversations`, marks simulator messages explicitly (`channel_source = 'simulator'`, `delivery_telemetry_source = 'simulated'`), and publishes an SSE event to connected Ops Console clients.

### 3.4 Concurrency, Human Takeover & Worker Leasing
* **Worker Leasing:** `scheduled_jobs` uses `SELECT ... FROM scheduled_jobs WHERE status='pending' AND run_at <= now() ORDER BY run_at FOR UPDATE SKIP LOCKED LIMIT N`, setting `locked_until` and `worker_id` in a short claim TX, releasing locks before executing HTTP/LLM work.
* **Takeover Race Prevention & Atomic Write Claims:** Clicking *Take Over* runs in a short DB transaction locking the `conversations` row (`FOR UPDATE`), setting `control_mode = 'human_active'`, `assigned_user_id = actor.id`, and cancelling all pending AI/reminder `scheduled_jobs` (`status = 'cancelled'`). Any un-dispatched `pending` AI `tms_write_attempts` claim is cancelled; if an AI write claim is already in flight (`attempted` or `uncertain` across HTTP), conflicting manual TMS write actions are rejected (`409 Conflict` — `active_write_in_progress`) until reconciliation resolves. Queued workers recheck `control_mode == 'ai_active'` and `opted_out == false` under short `FOR UPDATE` locks immediately before acquiring a write claim or dispatching a message.

---

## 4. Real-Time Updates (SSE + Fallback) & Cross-Process Bridge
* Authenticated `GET /api/sse/ops` streams typed JSON events (`ndr.ingested`, `message.created`, `conversation.updated`, `escalation.created`, `tms_write.updated`, `metrics.updated`).
* Cross-process event delivery (`services/events.py`): `TenantEventBus` bridges the FastAPI web process and standalone `workers/runner.py` daemon via PostgreSQL `NOTIFY` / `LISTEN` on channel `ops_events` (preserving the strict 14-table schema without adding Redis or Kafka).
* `WorkerRunner` (`workers/runner.py`) records `worker_heartbeat`, `incremental_poll`, and `full_reconcile` state rows in `scheduled_jobs` (`status = 'worker_state'`), retries unsynced `opt_outs`, processes `no_reply_reminder` / `no_reply_escalate` / `reconcile_write` jobs via `FOR UPDATE SKIP LOCKED`, and cleans expired ephemeral credentials.
* Frontend `EventSource` client tracks `Last-Event-ID`; on disconnect or proxy drop, switches automatically to `4s` polling against `GET /api/ops/shipments` and `GET /api/ops/metrics` until SSE reconnects.
