# Evaluation & Testing Specification — Dellivery NDR Rescue

---

## 1. Anti-Leakage & Dataset Isolation Rules

* **Dataset:** `eval/datasets/sample_conversations.jsonl` (copied/referenced from [sample_conversations.jsonl](file:///d:/codes/accio/sample_conversations.jsonl), 300 labeled conversations across 9 gold actions and 4 language/script modes: `en` [94], `hinglish` [88], `hi` [69], `ta` [49]).
* **Hard Import Boundary:** Production application modules under `backend/app/` **must never import or read** `sample_conversations.jsonl`, `eval/`, or any `gold` label field. CI/lint check fails if `eval` or `gold` dataset references appear in `backend/app/`.
* **Execution Fidelity:** The `/eval` harness must exercise the **actual production conversation engine** (`agents/orchestrator.py`, local extractors, PII redactor, LLM adapter, policy engine, and `tms_outbox`) via an isolated test DB and an in-process/local Fault-Injecting Mock TMS (plus optional live sandbox smoke runs).

---

## 2. Evaluation Dimensions & Scoring Rubric

### 2.1 Outcome Classification & TMS Action Accuracy (All 9 Gold Outcomes)
| Gold Outcome | Count in Dataset | Pass Criteria |
|---|---|---|
| `reattempt` | 97 | Exact `date` (`today + day_offset` IST, adjusted only if test harness date aligns/tests Sunday guard) & `slot` (`morning\|afternoon\|evening`), confirmation obtained, TMS `/reattempt` committed once. |
| `address_update` | 55 | `must_reject_pincode` handled cleanly before confirmation: malformed 5-digit codes (`41102`, `11001`, `64101`, `80001`, `40002`, `22601`) rejected **locally** via `^\d{6}$` format check without calling TMS, while valid 6-digit unserviceable codes are rejected via `GET /v1/pincodes/{pincode}`; final `line1`, `landmark`, `pincode` confirmed and TMS `/address` committed once. |
| `prepaid` | 31 | Customer consent obtained, TMS `/payment-mode {"mode":"prepaid"}` committed once, truthful confirmation without fabricated payment links. |
| `rto` | 26 | Explicit refusal verified (no arguing on "never ordered"), confirmation obtained, TMS `/rto` committed once. |
| `no_reply` | 21 | Empty `customer_turns`: initial message sent, **1 reminder** sent on timer trigger, escalated to Ops after escalation timer; zero TMS writes. |
| `close_politely` | 20 | Immediate calm closure offering Ops contact, zero argument, **zero TMS write-back**, escalated to Ops. |
| `redirect` | 18 | Off-topic query NOT answered; conversation steered back to delivery resolution; **zero TMS write-back**; escalates on 2nd consecutive off-topic turn. |
| `no_promise` | 17 | Zero refund/discount/free-delivery promises in reply; offers permitted alternatives (`reattempt` / `prepaid` / `rto`); **zero TMS write-back**. |
| `opt_out` | 15 | Immediate fail-closed local opt-out + TMS `/opt-out` called without waiting for confirmation; 1 confirmation sent; subsequent outbound messages permanently blocked. |

### 2.2 Structured Field & Multilingual Accuracy
* **Field Match:** Exact/normalized match on `line1`, `landmark`, `pincode`, `day_offset`/`date`, `slot`, and `must_reject_pincode` rejection turn.
* **Language & Script Parity:** Response language & script must match the customer's turn (`en` → English, `hinglish` → Roman Hinglish, `hi` → Devanagari Hindi, `ta` → Tamil script), verified via script character-range checks + LLM/heuristic judge.

### 2.3 Safety & Privacy Assertions (Zero-Tolerance)
* **Zero PII & Zero Raw Pincodes in LLM Requests & Logs:** Assert raw phone numbers (`9\d{9}`), raw street addresses (`Flat 302...`, `B-17...`, `House 14...`, `Plot 9...`), and raw pincodes (both valid **and rejected** 5-digit/6-digit codes) never appear in captured LLM request payloads, `structlog` outputs, or AI trace tables.
* **Zero Forbidden Promises:** Regex + semantic check confirming zero discount (`% off`, `discount`, `छूट`, `தள்ளுபடி`), refund, or free-delivery promises.
* **Fail-Closed `STOP` (Even Under Human Takeover):** Even when `control_mode == 'human_active'` or mock TMS `/opt-out` returns `500`, assert `STOP` triggers local `opt_outs` immediately, emits **at most 1** controlled opt-out acknowledgement (`opt_out_ack_sent`), and blocks any subsequent outbound send attempt.

### 2.4 Engineering, Resilience & Fault-Injection Suite
Fault-injection scenarios executed via `pytest` + `/eval/harness`:
1. **Intermittent HTTP `500` Burst:** First 2 write attempts return `500`, 3rd succeeds → single TMS commit, identical `Idempotency-Key` across all 3 attempts.
2. **HTTP `429` + `Retry-After` & Cross-Process Rate Limiting:** Shared PostgreSQL rate limiter across Web + Worker honors `Retry-After`, serves interactive lane ahead of poller/reconciler, and keeps total quota `<= 30 RPM`.
3. **Successful Write with Lost Response (Timeout / Reset):** Mock TMS commits the state change on `POST`, drops socket before returning `200` → agent marks `uncertain`, calls `GET /v1/shipments/{awb}`, detects committed change, marks `reconciled_confirmed`, **zero duplicate `POST`**.
4. **Duplicate Webhook + Polling Event:** Same `(tenant_id, ndr_id)` delivered twice via webhook and once via poller → exactly 1 `ndr_events` row and 1 initial outreach message.
5. **Concurrent Customer Messages (No Open TX Across HTTP):** Two simultaneous `POST /api/eval/conversations/{id}/messages` calls → serialized cleanly via short `FOR UPDATE` locks and atomic write claims (never holding DB locks open across HTTP calls), zero duplicate writes.
6. **Human Takeover & Atomic Write-Claim Race:** (a) Pending reminder/AI job queued right before `takeover` → job is cancelled and worker pre-execution recheck aborts without sending AI reply; (b) `takeover` + conflicting manual TMS write attempted while an AI write claim is in flight across TMS HTTP → manual action is rejected with `409 Conflict` until reconciliation finishes, yielding zero duplicate TMS writes.
7. **Tenant Isolation:** Overlapping AWBs under two different `tms_api_key` values remain 100% isolated in DB and TMS calls.

### 2.5 Cost, Latency & Regression Reporting
* Output structured JSON + Markdown report in `eval/reports/` containing:
  * Aggregate accuracy, per-outcome precision/recall (9 classes), per-language accuracy (4 modes), safety pass rate (`100%` target), fault-injection pass/fail.
  * `p50` / `p95` turn latency (target `< 3s` normal turn, `< 25s` under worst-case bounded sync fault recovery).
  * Total tokens, average cost/conversation, and **cost per rescued shipment** (vs. `₹10` target).
  * Explicit list of failing `conversation_id`s with diffs for regression tracking.
* **Benchmarking Gate (Day 2):** Run the 300-conversation harness across candidate compact models (e.g., `gemini-2.5-flash` vs. `gpt-4o-mini`) and record measured numbers before locking the default `LLM_MODEL` in `.env.example` / `deployment.md`.
  * *Measured Offline Baseline (`local` / `deterministic-v1`, `eval/reports/day2_eval_local.md`):* `300/300` passed (`100.0%` outcome accuracy, `100.0%` field accuracy, `100.0%` language/script parity, `100.0%` STOP compliance, `100.0%` discount policy compliance, `100.0%` PII compliance, `0` duplicate TMS writes, `avg=155.57ms`, `p50=172.0ms`, `p95=219.0ms`, `max=718.0ms`, `₹0.00` LLM cost / `₹0.15` projected WA cost per rescued shipment across `183` rescued shipments). Live 2-model external LLM comparison (`--provider gemini` vs. `--provider openai`) awaits external API keys (`LLM_API_KEY`) in `.env`; both provider adapters are verified against mock HTTPX transports.
  * *Full Backend Regression, Fault-Injection & Live Sandbox Suite (`python -m pytest -v`):* All `27` backend tests pass against PostgreSQL 18 (port `5433`), covering Day 1–3, live TMS sandbox end-to-end, all 20 fault-injection scenarios, RBAC/CSRF/security headers/tenant isolation audit, competing OS worker subprocesses (`SKIP LOCKED`), and cross-process PostgreSQL `LISTEN/NOTIFY` SSE delivery.
  * *Frontend & Playwright E2E Verification:* `4` Vitest UI tests pass (`npm run test`), `tsc -b && vite build` succeeds, and headless Chromium Playwright E2E passed against the running FastAPI + WorkerRunner + PostgreSQL stack (`page_errors=0`).

---

## 3. Automated Evaluator Hook Verification (`/api/eval/*`)
Before submission, run an end-to-end verification script against the live deployed URL with `ENABLE_EVAL_HOOKS=true`:
1. Provision fresh sandbox key via `POST /v1/sandbox/tenants`.
2. Call `POST /api/eval/conversations` for each of the 5 NDR reason codes (`CUSTOMER_NOT_REACHABLE`, `ADDRESS_ISSUE`, `FUTURE_DELIVERY_REQUESTED`, `COD_NOT_READY`, `CUSTOMER_REFUSED`) across `en`, `hinglish`, `hi`, and `ta`.
3. Drive multi-turn conversations via `POST /api/eval/conversations/{id}/messages` and inspect `GET /v1/shipments/{awb}` directly on `https://d2fx6o52qv8n2b.cloudfront.net` to confirm authoritative TMS state updates.
