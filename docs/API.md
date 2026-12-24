# API Contracts — Dellivery NDR Rescue

---

## 1. Verified External TMS Sandbox API Contracts

**Base URL:** `https://d2fx6o52qv8n2b.cloudfront.net`  
**Auth Header:** `Authorization: Bearer <tms_api_key>`  
**Rate Limit:** `30 requests/minute/key` (`HTTP 429` + `Retry-After` header). Service is flaky (`5xx` must be retried).  
**Idempotency:** All write `POST /v1/shipments/{awb}/*` endpoints accept `Idempotency-Key: <uuid>` header.  
**Reattempt Constraint:** `date` must be `today` through `today + 3 days` in IST (`Asia/Kolkata`), never Sunday.

### 1.1 Documented Endpoints (Empirically Verified Against Live TMS Sandbox on Day 1)

| Method & Path | Purpose | Documented Request Schema | Day 1 Live Verification & Response Notes |
|---|---|---|---|
| `GET /health` | Service health check | None | Verified `200`: `{"ok": true}`. |
| `POST /v1/sandbox/tenants` | Create isolated sandbox tenant & API key | `{"name": "<string>"}` | Verified `201`: `{"tenant_id": "<str>", "api_key": "<40-char>", "ndr_events": 2000}`. |
| `GET /v1/ndr` | List NDRs or fetch by AWB | Query: `status=open\|closed`, `page=1`, `per_page=50`, or `?awb=<awb>` | Verified `200`: `{"data": [...], "page": 1, "per_page": 50, "total": 2000, "next_page": 2\|null}`. **Confirmed NOT sorted chronologically** — timestamp early-stopping MUST remain disabled; iterate until `next_page: null`. |
| `GET /v1/shipments/{awb}` | Fetch shipment status & timeline | Path: `awb` | Verified `200`: `{"awb", "brand", "status", "payment_mode", "cod_amount", "address", "next_attempt", "opted_out", "timeline": [{"at", "event", "detail"}], "payment_link"?}`. Supports deterministic lost-response reconciliation. |
| `POST /v1/shipments/{awb}/reattempt` | Schedule reattempt | `{"date":"YYYY-MM-DD","slot":"morning\|afternoon\|evening","note":"<string>"}` | Verified `200`: `status="REATTEMPT_SCHEDULED"`, `next_attempt={"date","slot"}`, closes NDR, idempotent replay on identical `Idempotency-Key`. |
| `POST /v1/shipments/{awb}/address` | Update delivery address | `{"line1":"<string>","landmark":"<string>","city":"<string>","pincode":"<string>"}` | Verified `200` on serviceable pincode (`600020`, appends `ADDRESS_UPDATED` timeline event); **`422 NOT_SERVICEABLE`** on unserviceable pincode (`110001`). |
| `POST /v1/shipments/{awb}/payment-mode` | Switch COD to prepaid | `{"mode":"prepaid"}` | Verified `200`: sets `payment_mode="PREPAID_PENDING"`, returns **`payment_link` URL**, and appends `PAYMENT_LINK_SENT` timeline event. |
| `POST /v1/shipments/{awb}/rto` | Mark shipment RTO | `{"reason":"<string>"}` | Verified `200`: sets `status="RTO_CONFIRMED"` and appends `RTO_CONFIRMED` timeline event. |
| `POST /v1/shipments/{awb}/opt-out` | Record customer opt-out | `{}` | Verified `200`: sets `opted_out=true` and appends `CUSTOMER_OPTED_OUT` timeline event. |
| `GET /v1/pincodes/{pincode}` | Check pincode serviceability | Path: `pincode` (6-digit string) | Verified `200`: `{"pincode", "valid": true\|false, "serviceable": true\|false}` (`41102` → `valid:false`; `110001` → `valid:true,serviceable:false`; `600020` → `valid:true,serviceable:true`). Local `^\d{6}$` guard rejects 5-digit codes without using quota. |
| `POST /v1/webhooks` | Register webhook URL for `ndr.created` | `{"url":"<https_url>"}` | Verified `200`: `{"url": "..."}` (**no signing secret returned**), confirming zero-trust wake-up `GET /v1/ndr?awb=` verification. |
| `POST /v1/sandbox/ndr` | Create fresh test NDR | `{"reason_code":"<string>","language":"<string>","customer_name":"<string>"}` | Verified `201`: returns created NDR item with generated `ndr_id` and `awb`. |

### 1.2 Verified Rate-Limit & Fault Behavior (Day 1 Probe)
* **Rate Limiting:** Standard `200` responses include **no** `X-RateLimit-*` headers. Request **#31** in a 60s window triggers **`HTTP 429`** with header `Retry-After: <seconds>` (e.g., `36`) and body `{"error": {"code": "RATE_LIMITED", "message": "Too many requests"}}`. Our `25 RPM` shared ceiling (`10 RPM` reserved interactive + `15 RPM` low-priority max) prevents crossing 30 RPM.
* **Timeline Reconciliation Map (`GET /v1/shipments/{awb}`):**
  * `reattempt`: `status == "REATTEMPT_SCHEDULED"`, `next_attempt`, timeline `"REATTEMPT_SCHEDULED"`
  * `address`: updated `address`, timeline `"ADDRESS_UPDATED"`
  * `payment_mode`: `payment_mode == "PREPAID_PENDING"`, non-null `payment_link`, timeline `"PAYMENT_LINK_SENT"`
  * `rto`: `status == "RTO_CONFIRMED"`, timeline `"RTO_CONFIRMED"`
  * `opt_out`: `opted_out == true`, timeline `"CUSTOMER_OPTED_OUT"`

> **Contract Discipline:** Undocumented endpoints (e.g., `/payment-link`, `/cancel`, `/otp`) MUST NOT be assumed or called.

---

## 2. Mandatory Automated Evaluation API Hooks

Enabled **only** when `ENABLE_EVAL_HOOKS=true` (returns `404` when disabled). No interactive login required; protected by UUIDv4 `conversation_id`, request validation, size limits, and rate limits. Never logs or returns `tms_api_key`.

### 2.1 `POST /api/eval/conversations`
* **Purpose:** Look up shipment's NDR using the supplied `tms_api_key`, create/bind tenant session via HMAC credential lookup, initialize the conversation for its `reason_code` & `preferred_language`, and return initial customer-facing messages.
* **Request (`application/json`):**
  ```json
  {
    "awb": "DLV123456789",
    "tms_api_key": "sk_sandbox_..."
  }
  ```
* **Response (`200 OK`):**
  ```json
  {
    "conversation_id": "550e8400-e29b-41d4-a716-446655440000",
    "messages": [
      { "text": "Hi Kavya, your Wakefit order (Kurta, ₹399 COD) could not be delivered..." }
    ]
  }
  ```
* **Error Responses:** `400` (missing/invalid fields), `401/403` (invalid `tms_api_key` rejected by TMS), `404` (`ENABLE_EVAL_HOOKS=false` or AWB/NDR not found in TMS), `503` (TMS unreachable after bounded retries).

### 2.2 `POST /api/eval/conversations/{id}/messages`
* **Purpose:** Process one customer turn through the production conversation engine and **block synchronously until all resulting policy checks and required TMS write-backs/reconciliations complete** (within the standardized `25s` sync budget, `SYNC_EVAL_TIMEOUT_SECONDS=25`).
* **Request (`application/json`):**
  ```json
  {
    "text": "Haan sahi hai"
  }
  ```
* **Response (`200 OK`):**
  ```json
  {
    "messages": [
      { "text": "Shukriya! Aapki delivery 2026-12-23 (evening) ke liye schedule kar di gayi hai." }
    ]
  }
  ```
* **Guarantees:**
  * Acquires PostgreSQL row lock on `conversation_id` to serialize concurrent calls.
  * Never claims a TMS action succeeded if write state is `uncertain` or `pending_reconciliation`.
  * Returns `503` (or honest processing/escalation response per policy if non-write failure vs. unverified write timeout) without faking success.

---

## 3. Webhook Ingestion Endpoint

### 3.1 `POST /api/webhooks/tms`
* **Trust Model:** Zero-trust wake-up signal. Validates optional shared secret/signature if TMS supports it; parses `event` (`ndr.created`), `awb`, `ndr_id`.
* **Execution:** Enqueues/triggers verified `GET /v1/ndr?awb={awb}` against TMS before persisting or initiating outreach. Deduplicates via `(tenant_id, ndr_id)`.
* **Response:** `202 Accepted {"accepted": true}`.

---

## 4. Authenticated Application & Operations APIs

All routes below require signed session/JWT auth (`Authorization: Bearer` or `HttpOnly` cookie with CSRF token) and enforce backend RBAC + `tenant_id` scoping.

### 4.1 Authentication (`/api/auth`)
* `GET /api/auth/config` — Public runtime flags (`{"demo_auth_enabled": bool, "enable_eval_hooks": bool}`) so the Login UI hides/shows the demo switcher strictly matching backend config.
* `POST /api/auth/login` — Email/password (or demo role login when `DEMO_AUTH_ENABLED=true`). Sets `HttpOnly` JWT session cookie (`SameSite=Lax`, `Secure` when HTTPS / `X-Forwarded-Proto: https`) + CSRF cookie and returns user profile (`id`, `role`, `tenant_id`).
* `POST /api/auth/logout` — Revokes session.
* `GET /api/auth/me` — Returns current authenticated user & role.

### 4.2 Customer Chat Simulator (`/api/simulator`, Roles: `ndr_agent`, `ops_head`, `admin`)
* `GET /api/simulator/shipments?q={awb}` — Search tenant shipments with masked PII (`phone_masked`).
* `POST /api/simulator/conversations` — Start/open simulator chat for an existing AWB (`{"awb": "..."}`).
* `POST /api/simulator/conversations/{id}/messages` — Send customer message through the **exact same** core engine as `/api/eval/*`; returns messages with `channel_source: "simulator"` and `delivery_telemetry_source: "simulated"` (explicitly distinguishing simulator states from live WhatsApp BSP webhooks) plus optional UI quick-reply chip hints. Malformed pincodes (non-`^\d{6}$`, e.g., `41102`) are rejected locally without consuming TMS `GET /v1/pincodes/{pincode}` quota.
* `POST /api/simulator/ndr` — Create fresh test NDR via TMS `POST /v1/sandbox/ndr` (restricted to `admin` / `ops_head` or `ndr_agent` when `ENABLE_SIMULATOR_NDR_CREATE=true`; rate-limited).

### 4.3 Operations Console (`/api/ops`, Roles: `ndr_agent`, `ops_head`, `admin`)
* `GET /api/ops/shipments` — Paginated list with filters (`queue_bucket`, `status`, `brand`, `reason_code`, `language`, `date_from`, `date_to`, `awb`). Phones masked (`******1521`).
* `GET /api/ops/shipments/{awb}` — Shipment detail, active/past conversations (with simulator vs. provider telemetry badges), decrypted authorized message/address fields, structured outcome, `tms_write_attempts`, and full `timeline_events`.
* `POST /api/ops/shipments/{awb}/reveal-phone` (`ndr_agent`, `ops_head`) — Returns full phone for follow-up and writes audited `pii_revealed` timeline event.
* `POST /api/ops/conversations/{id}/takeover` (`ndr_agent`, `ops_head`) — Locks AI, cancels pending `scheduled_jobs` and un-dispatched `pending` AI write claims, assigns operator. If an AI write claim is already in flight across TMS HTTP, surfaces `active_write_in_progress` so manual actions cannot race it.
* `POST /api/ops/conversations/{id}/resume` (`ndr_agent`, `ops_head`) — Resumes AI only after context confirmation; returns `409 Conflict` if `opted_out`, `closed`, or terminal TMS write exists.
* `POST /api/ops/conversations/{id}/messages` (`ndr_agent`, `ops_head`) — Sends operator reply; returns `403/409` if `opted_out`.
* `POST /api/ops/conversations/{id}/escalate` (`ndr_agent`, `ops_head`) — Marks/updates escalation reason and priority.
* `POST /api/ops/shipments/{awb}/actions/{reattempt|address|payment-mode|rto|opt-out}` (`ndr_agent`, `ops_head`) — Policy-guarded manual TMS write endpoints using the shared Policy Engine + atomic write claim + durable outbox (`409 Conflict` if another active write claim is in flight; 6-digit format validated locally before `GET /v1/pincodes/{pincode}`).
* `GET /api/ops/metrics` (`ops_head`, `admin`, `ndr_agent`) — Supports `?brand=&date_from=&date_to=`. Strictly separates event-level denominators (`total_ndrs`, `contacted_ndrs`, `sla_30m_pct`) from shipment-level denominators (`unique_shipments`, `contacted_shipments`, `rescued_shipments`, `rescue_rate_pct`, `rto_shipments`, `rto_rate_pct`), splits `simulated_outbound_messages` from `verified_provider_outbound_messages`, reports both `median_resolution_minutes` (`resolved_at - attempted_at`) and `median_handling_minutes` (`resolved_at - first_contacted_at`), reports detailed LLM token/cost + projected WA spend + ROI + counterfactual assumption, marks `31%` RTO baseline as `baseline_verified: false` (provisional), and returns per-brand metrics across all 10 brands.
* `GET /api/sse/ops` (`ndr_agent`, `ops_head`, `admin`) — SSE stream of live queue/chat/metric events bridged across Web and Worker processes via PostgreSQL `LISTEN/NOTIFY` (`ops_events`).

### 4.4 Brand Configuration & Admin (`/api/brand-configs`, `/api/admin`)
* `GET /api/brand-configs` / `PUT /api/brand-configs/{brand_id}` (`ops_head`, `admin`) — Backend endpoints implemented for P2 guardrailed config (`tone`, `allowed_actions`, `default_language`); frontend Brand Settings editor deferred/pending Day 5 if prioritized.
* `GET /api/admin/health` (`admin`, `ops_head`) — Reports checked timestamp, PostgreSQL connectivity, live TMS `/health` reachability + sanitized error, shared Web/Worker rate-limit usage + `retry_after_until` cooldown, `TmsClient` circuit breaker state, `worker` heartbeat (`worker_id`, `alive`), `poller` lag + last full reconciliation, webhook status, `queue` (`pending_jobs`, `leased_jobs`, `failed_jobs`, `pending_tms_writes`, `pending_reconciliations`), `llm` provider health (`local_deterministic` / `configured` / `missing_api_key`), and recent sanitized write errors.
* `POST /api/admin/tenants` (`admin`) — Create tenant via TMS `POST /v1/sandbox/tenants` or rotate encrypted API key for an existing `tenant_id`.
* `POST /api/admin/register-webhook` (`admin`) — Registers `https://<public-domain>/api/webhooks/tms` with the TMS via `POST /v1/webhooks {"url": "..."}` using the resilient TMS client and persists webhook registration status/timestamp for `/api/admin/health`. Returns `{"registered": true, "webhook_url": "...", "registered_at": "..."}` (or sanitized `502/503` on TMS failure).
* `POST /api/admin/poll-now` (`admin`) — Trigger manual incremental/full reconciliation sweep.
* `GET /api/admin/audit-export` (`admin`, `ops_head`) — Export sanitized JSON/CSV audit timeline.
