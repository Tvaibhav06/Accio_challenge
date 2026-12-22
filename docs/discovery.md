# Discovery Document: Dellivery NDR Rescue Pilot

**Prepared by:** Forward Deployed Engineer (5-Day Placement) | **Client Sponsor:** Ritu Malhotra (Head of Last-Mile Operations) | **Date:** December 21, 2026

---

## 1. Users & Stakeholders

| Role | Who | Primary Need |
|---|---|---|
| **Operations Head** | Ritu Malhotra | Reduce RTO losses, monitor real-time rescue & RTO rates, enforce ₹10/rescue cost discipline, oversee desk performance. |
| **NDR Desk Lead & Agents** | Fatima + 40-person Gurugram desk | Eliminate blind spreadsheet calling; monitor live multilingual chats; take over escalated/abusive/complex cases; trigger validated TMS updates. |
| **TMS / Integration Engineer** | Karan | Protect legacy TMS (`30 RPM/key`, flaky `5xx`, unreliable webhooks) via rate-limiting, polling reconciliation, pincode checks, and `Idempotency-Key` writes. |
| **D2C Customers** | End buyers across ~2,000 brands | Fast, clear WhatsApp-style resolution in English, Hinglish (Roman), Hindi (Devanagari), or Tamil without spam or friction. |
| **System Administrator** | Technical Operator | Manage tenant API keys, monitor poller/webhook/queue health, audit logs, and evaluation flags. |

---

## 2. Existing Workflow & Current Operational Problems

* **Scale & Failure Rate:** Dellivery ships for ~2,000 D2C brands. Roughly **18% of COD shipments** fail on first attempt, generating a Non-Delivery Report (NDR) across five primary causes: `CUSTOMER_NOT_REACHABLE`, `ADDRESS_ISSUE`, `FUTURE_DELIVERY_REQUESTED`, `CUSTOMER_REFUSED`, and `COD_NOT_READY`.
* **Manual Bottleneck:** A 40-person team in Gurugram calls customers sequentially from spreadsheets. Contact rate is only **~35%**, and outreach frequently happens *after* couriers have already marked shipments for Return to Origin (RTO).
* **Financial & Churn Impact:** Every RTO costs the brand **₹150–₹200** in two-way freight. High RTO rates (baseline cited at **31%** on pilot scope) are causing D2C brands to churn from Dellivery.
* **Legacy System & Compliance Fragility:** The legacy TMS enforces a strict **30 requests/min/key** cap, drops webhook events, throws intermittent `5xx` errors, and previously caused **duplicate courier reattempts** when a vendor retried without `Idempotency-Key`. Legal prohibits sending customer phone numbers or addresses to third-party AI logs, requires immediate `STOP` opt-out enforcement, and brands prohibit unauthorized discount/refund promises.

---

## 3. Business Goals & Success Metrics

| Category | Metric / Target | Measurement & Scope Notes |
|---|---|---|
| **4-Week Business Targets** | RTO rate `< 24%` (from `31%` baseline); Reattempt success `> 70%`; Median resolution `< 2 hours`. | Requires post-pilot 4-week cohort verification and courier final-delivery callbacks. |
| **Pilot Operational Targets** | Contact **100%** of eligible NDRs within **30 minutes** of `attempted_at`; Cost per rescued shipment **≤ ₹10** (or Finance-justified ROI vs. ₹150–₹200 RTO loss); full Ops Desk visibility & human takeover. | Measured live in Operations Console using strict rescue denominator (`reattempt`, `address_update`, `prepaid` confirmed in TMS). |
| **Hackathon / Sandbox Measurables** | Automated `/api/eval/*` pass rate; 300-conversation benchmark accuracy across 9 outcomes & 4 language/script modes; zero duplicate TMS writes under lost-response faults; PII-free AI logs. | Sandbox lacks live final courier delivery events for most shipments; pending reattempts and **simulated chat statuses** are reported separately from real delivery/BSP telemetry. |

---

## 4. Scope & Non-Scope

**In Scope (5-Day Pilot):**
* Resilient TMS integration (`GET /v1/ndr`, `GET /v1/shipments/{awb}`, `GET /v1/pincodes/{pincode}`, idempotent writes, priority rate limiter, polling + webhook reconciliation, lost-response recovery).
* Autonomous multilingual chat agent (`en`, Roman `hinglish`, Devanagari `hi`, Tamil `ta`) handling all 5 NDR reasons and 9 gold outcomes (`reattempt`, `address_update`, `prepaid`, `rto`, `no_reply`, `close_politely`, `redirect`, `no_promise`, `opt_out`).
* Built-in WhatsApp-style Customer Chat Simulator + mandatory `/api/eval/*` automated evaluation endpoints.
* Operations Console (live triage queue, search/filters, timeline, RBAC, hard human takeover, policy-guarded manual actions, metrics & ₹10/rescue unit economics, brand analytics, admin health).
* Fail-closed `STOP` enforcement and programmatic PII isolation (zero raw phones/addresses sent to third-party LLMs or logs).

**Out of Scope (Post-Hackathon Roadmap):**
* Outbound automated voice calling for non-responsive customers (`P3`).
* Live Meta WhatsApp Business API / Twilio BSP production onboarding & template approval (`P3` — modular adapter provided).
* External payment-gateway checkout/settlement webhooks (`P3` — pilot uses documented TMS `/payment-mode` endpoint).
* Enterprise SSO/SAML and multi-region Kubernetes/Kafka scaling (`P3`).

---

## 5. Key Risks & Assumptions

**Top Risks:**
1. *TMS Rate-Limit Exhaustion (`30 RPM/key`):* Background 2,000-event pagination starving live customer writes → Mitigated via a shared Web/Worker PostgreSQL priority rate limiter (`25 RPM` ceiling, `10 RPM` reserved interactive lane), `60s` incremental polling, `30m` paced full reconciliation, and local `^\d{6}$` pincode pre-validation.
2. *Duplicate Reschedules on Lost Responses:* Network timeout after TMS commits → Mitigated by pre-persisted outbox, stable `Idempotency-Key` reuse, and `GET /v1/shipments/{awb}` reconciliation before retry.
3. *PII Leakage via Address Corrections:* Raw addresses or pincodes sent to external LLMs → Mitigated by local deterministic Indian address parsing, encrypted-at-rest storage, and sanitized context flags to LLM.
4. *Takeover Race Conditions:* AI replying or writing after human takeover → Mitigated by short PostgreSQL row locks (never held across HTTP), job cancellation on takeover, atomic write-operation claims, and pre-execution state rechecks.

**Core Assumptions:**
* TMS sandbox `GET` endpoints expose sufficient state/timeline fields to reconcile ambiguous writes (schema verified on Day 1).
* Client's 31% RTO baseline cohort/denominator will be confirmed with Ops before formal 4-week ROI comparison.
* Configurable `30-day active / 90-day archive` retention awaits Dellivery Legal sign-off; simulator stands in for WhatsApp BSP during the 5-day build.
