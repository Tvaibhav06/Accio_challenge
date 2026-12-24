import React from "react";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import App from "../App";

// Mock EventSource cleanly for jsdom
class MockEventSource {
  static instances: MockEventSource[] = [];
  url: string;
  listeners: Record<string, Array<(e: MessageEvent) => void>> = {};
  onopen: (() => void) | null = null;
  onerror: (() => void) | null = null;

  constructor(url: string) {
    this.url = url;
    MockEventSource.instances.push(this);
  }
  addEventListener(type: string, cb: (e: MessageEvent) => void) {
    this.listeners[type] = this.listeners[type] || [];
    this.listeners[type].push(cb);
  }
  close() {}
}

describe("Dellivery NDR Rescue Frontend", () => {
  let fetchMock: ReturnType<typeof vi.fn>;

  beforeEach(() => {
    MockEventSource.instances = [];
    vi.stubGlobal("EventSource", MockEventSource);
    fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
  });

  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
  });

  function jsonResp(data: unknown, status = 200) {
    return Promise.resolve({
      ok: status >= 200 && status < 300,
      status,
      json: () => Promise.resolve(data),
    });
  }

  it("handles login, role-specific navigation, queue filters, takeover, resume 409, and manual action modal", async () => {
    let currentRole: "ndr_agent" | "ops_head" | "admin" = "ndr_agent";
    let takenOver = false;

    fetchMock.mockImplementation((input: string | URL, init?: RequestInit) => {
      const url = String(input);
      if (url === "/api/auth/config") {
        return jsonResp({ demo_auth_enabled: true, enable_eval_hooks: true });
      }
      if (url === "/api/auth/me") {
        return jsonResp({ detail: "Not authenticated" }, 401);
      }
      if (url === "/api/auth/login") {
        const body = JSON.parse(String(init?.body || "{}"));
        currentRole = body.demo_role || "ndr_agent";
        return jsonResp({
          id: "u1",
          tenant_id: "t1",
          email: "fatima@dellivery.example",
          name: "Fatima Khan",
          role: currentRole,
          demo_auth_enabled: true,
        });
      }
      if (url.startsWith("/api/ops/shipments?")) {
        return jsonResp({
          items: [
            {
              awb: "DLVTEST100",
              brand: "Wakefit",
              customer_first_name: "Kavya",
              phone_masked: "******1521",
              reason_code: "CUSTOMER_NOT_REACHABLE",
              language: "hinglish",
              conversation_id: "conv-1",
              conversation_status: takenOver ? "escalated" : "awaiting_reply",
              control_mode: takenOver ? "human_active" : "ai_active",
              assigned_operator: takenOver ? "Fatima Khan" : null,
              outcome_action: null,
              escalation_reason: null,
              has_inflight_write: false,
              pending_action_status: null,
              opted_out: false,
              cod_amount: 399,
              payment_mode: "COD",
              attempted_at: "2026-12-23T06:00:00Z",
              sla_deadline_at: "2026-12-23T06:30:00Z",
              last_activity_at: "2026-12-23T06:05:00Z",
            },
          ],
          page: 1,
          per_page: 25,
          total: 1,
          bucket_counts: {
            escalated: takenOver ? 1 : 0,
            ai_active: takenOver ? 0 : 1,
            human_active: takenOver ? 1 : 0,
            pending_reconciliation: 0,
            rescued: 0,
            rto_opted_out: 0,
            all: 1,
          },
        });
      }
      if (url === "/api/ops/shipments/DLVTEST100") {
        return jsonResp({
          shipment: {
            id: "s1",
            awb: "DLVTEST100",
            brand: "Wakefit",
            customer_first_name: "Kavya",
            phone_masked: "******1521",
            preferred_language: null,
            payment_mode: "COD",
            cod_amount: 399,
            tms_status: "NDR",
            final_delivery_status: "pending",
            opted_out: false,
            city: "Mumbai",
            pincode: "400013",
            address: null,
            next_attempt: null,
            payment_link: null,
          },
          ndr: {
            ndr_id: "NDR100",
            reason_code: "CUSTOMER_NOT_REACHABLE",
            courier_remark: "Phone off",
            attempt_no: 2,
            attempted_at: "2026-12-23T06:00:00Z",
            tms_status: "open",
            sla_deadline_at: "2026-12-23T06:30:00Z",
            first_contacted_at: "2026-12-23T06:01:00Z",
            resolved_at: null,
          },
          conversation: {
            id: "conv-1",
            status: "awaiting_reply",
            control_mode: takenOver ? "human_active" : "ai_active",
            assigned_user_id: takenOver ? "u1" : null,
            assigned_operator: takenOver ? "Fatima Khan" : null,
            active_language: "hinglish",
            current_intent: null,
            outcome_action: null,
            structured_outcome: null,
            escalation_reason: null,
            opt_out_ack_sent: false,
            has_inflight_write: false,
            has_terminal_confirmed_write: false,
          },
          messages: [
            {
              id: "m1",
              direction: "outbound",
              sender_type: "ai",
              text: "Hi Kavya, your Wakefit order could not be delivered.",
              language: "en",
              channel_source: "simulator",
              delivery_telemetry_source: "simulated",
              delivery_status: "sent",
              created_at: "2026-12-23T06:01:00Z",
            },
          ],
          tms_write_attempts: [],
          timeline: [
            {
              id: "tl1",
              event_type: "ndr_received",
              actor_type: "system",
              actor_id: null,
              actor_role: null,
              metadata: {},
              created_at: "2026-12-23T06:00:00Z",
            },
          ],
        });
      }
      if (url === "/api/ops/conversations/conv-1/takeover") {
        takenOver = true;
        return jsonResp({
          conversation_id: "conv-1",
          control_mode: "human_active",
          assigned_user_id: "u1",
          cancelled_jobs: 1,
          cancelled_pending_writes: 0,
          active_write_in_progress: false,
        });
      }
      if (url === "/api/ops/conversations/conv-1/resume") {
        return jsonResp({ detail: "Shipment is opted out (STOP cannot be reversed)." }, 409);
      }
      if (url === "/api/ops/shipments/DLVTEST100/actions/reattempt") {
        return jsonResp({
          awb: "DLVTEST100",
          action: "reattempt",
          write_status: "confirmed",
          payment_link: null,
          final_status: "resolved_rescued",
        });
      }
      return jsonResp({});
    });

    render(<App />);

    // Theme toggle works on login screen and adds .dark class to <html>
    const themeBtn = await screen.findByRole("button", { name: /Switch to dark mode/i });
    fireEvent.click(themeBtn);
    expect(document.documentElement.classList.contains("dark")).toBe(true);
    fireEvent.click(screen.getByRole("button", { name: /Switch to light mode/i }));
    expect(document.documentElement.classList.contains("dark")).toBe(false);

    // 1. Login screen renders & demo NDR Agent login works
    await waitFor(() => expect(screen.getByText("NDR Desk Agent")).toBeInTheDocument());
    fireEvent.click(screen.getByText("NDR Desk Agent"));

    // 2. Live Queue loads with masked phone and hides Admin System Health tab for ndr_agent
    await waitFor(() => expect(screen.getAllByText("DLVTEST100").length).toBeGreaterThan(0));
    expect(screen.queryByText("System & Audit")).not.toBeInTheDocument();
    expect(screen.getAllByText(/\*+1521/).length).toBeGreaterThan(0);

    // 3. AWB filter calls backend query
    fireEvent.change(screen.getByLabelText("Search by AWB"), { target: { value: "DLVTEST100" } });
    await waitFor(() =>
      expect(fetchMock).toHaveBeenCalledWith(expect.stringContaining("awb=DLVTEST100"), expect.anything())
    );

    // 4. Take Over button transitions to human_active and enables Resume AI
    fireEvent.click(screen.getByRole("button", { name: /Take Over/i }));
    await waitFor(() => expect(screen.getByRole("button", { name: /Resume AI/i })).toBeInTheDocument());

    // 5. Resume AI modal displays exact backend 409 conflict message
    fireEvent.click(screen.getByRole("button", { name: /Resume AI/i }));
    fireEvent.change(screen.getByLabelText(/Context Summary/i), { target: { value: "Test summary" } });
    fireEvent.click(screen.getByRole("button", { name: /Confirm Resume AI/i }));
    await waitFor(() =>
      expect(screen.getByText(/STOP cannot be reversed/i)).toBeInTheDocument()
    );
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));

    // 6. Manual action modal validates & submits through backend Policy Engine
    fireEvent.click(screen.getByRole("button", { name: /Schedule Reattempt/i }));
    fireEvent.click(screen.getByRole("button", { name: /Review & Confirm/i }));
    await waitFor(() => expect(screen.getByText(/Confirm TMS Write-Back/i)).toBeInTheDocument());
    fireEvent.click(screen.getByRole("button", { name: /Execute TMS Write/i }));
    await waitFor(() =>
      expect(fetchMock).toHaveBeenCalledWith(
        "/api/ops/shipments/DLVTEST100/actions/reattempt",
        expect.objectContaining({ method: "POST" })
      )
    );
  });

  it("renders Simulator quick replies, sends customer message, and displays honest 503 error", async () => {
    fetchMock.mockImplementation((input: string | URL, init?: RequestInit) => {
      const url = String(input);
      if (url === "/api/auth/config") {
        return jsonResp({ demo_auth_enabled: true, enable_eval_hooks: true });
      }
      if (url === "/api/auth/me") {
        return jsonResp({
          id: "u1",
          tenant_id: "t1",
          email: "ops@dellivery.example",
          name: "Ritu Malhotra",
          role: "ops_head",
          demo_auth_enabled: true,
        });
      }
      if (url === "/api/ops/metrics") {
        return jsonResp({
          total_ndrs: 1,
          unique_shipments: 1,
          contacted: 1,
          sla_30m_pct: 100,
          resolved: 0,
          rescued_shipments: 0,
          rescue_rate_pct: 0,
          rto_shipments: 0,
          rto_rate_pct: 0,
          reattempts_scheduled: 0,
          reattempts_awaiting_outcome: 0,
          reattempts_delivered: 0,
          reattempts_failed: 0,
          reattempt_success_pct: null,
          median_resolution_minutes: null,
          human_takeover_count: 0,
          pending_cases: 1,
          actual_llm_cost_inr: 0,
          projected_wa_cost_inr: 0,
          infra_cost_inr: 0,
          total_cost_inr: 0,
          cost_per_rescued_shipment_inr: null,
          cost_threshold_inr: 10,
          estimated_rto_savings_min_inr: 0,
          estimated_rto_savings_max_inr: 0,
          brand_breakdown: [],
        });
      }
      if (url.startsWith("/api/simulator/shipments")) {
        return jsonResp({
          items: [
            {
              awb: "DLVSIM99",
              brand: "Boat",
              customer_first_name: "Rohan",
              phone_masked: "******8811",
              preferred_language: "en",
              cod_amount: 999,
              payment_mode: "COD",
              tms_status: "NDR",
              opted_out: false,
              reason_code: "COD_NOT_READY",
              conversation_id: "conv-sim",
              conversation_status: "awaiting_reply",
              control_mode: "ai_active",
            },
          ],
        });
      }
      if (url === "/api/simulator/conversations") {
        return jsonResp({
          conversation_id: "conv-sim",
          awb: "DLVSIM99",
          brand: "Boat",
          customer_first_name: "Rohan",
          phone_masked: "******8811",
          reason_code: "COD_NOT_READY",
          cod_amount: 999,
          payment_mode: "COD",
          status: "awaiting_reply",
          control_mode: "ai_active",
          active_language: "en",
          opted_out: false,
          channel_source: "simulator",
          delivery_telemetry_source: "simulated",
          messages: [
            {
              id: "m0",
              direction: "outbound",
              sender_type: "ai",
              text: "Hi Rohan, cash was not ready. Switch to prepaid?",
              language: "en",
              channel_source: "simulator",
              delivery_telemetry_source: "simulated",
              delivery_status: "sent",
              created_at: "2026-12-23T06:00:00Z",
            },
          ],
          quick_replies: ["I want to pay online"],
        });
      }
      if (url === "/api/simulator/conversations/conv-sim/messages") {
        const body = JSON.parse(String(init?.body || "{}"));
        if (body.text === "Trigger503") {
          return jsonResp({ detail: "TMS unavailable" }, 503);
        }
        return jsonResp({
          conversation_id: "conv-sim",
          status: "awaiting_confirmation",
          control_mode: "ai_active",
          active_language: "hinglish",
          opted_out: false,
          channel_source: "simulator",
          delivery_telemetry_source: "simulated",
          messages: [{ text: "Please confirm prepaid switch?" }],
          transcript: [
            {
              id: "m0",
              direction: "outbound",
              sender_type: "ai",
              text: "Hi Rohan, cash was not ready. Switch to prepaid?",
              language: "en",
              channel_source: "simulator",
              delivery_telemetry_source: "simulated",
              delivery_status: "sent",
              created_at: "2026-12-23T06:00:00Z",
            },
            {
              id: "m1",
              direction: "inbound",
              sender_type: "customer",
              text: body.text,
              language: "hinglish",
              channel_source: "simulator",
              delivery_telemetry_source: "simulated",
              delivery_status: "delivered",
              created_at: "2026-12-23T06:01:00Z",
            },
            {
              id: "m2",
              direction: "outbound",
              sender_type: "ai",
              text: "Please confirm prepaid switch?",
              language: "en",
              channel_source: "simulator",
              delivery_telemetry_source: "simulated",
              delivery_status: "sent",
              created_at: "2026-12-23T06:01:01Z",
            },
          ],
          quick_replies: ["Yes, correct"],
        });
      }
      return jsonResp({});
    });

    render(<App />);
    // Ops Head defaults to Metrics & Cost
    await waitFor(() => expect(screen.getByText(/Operations & Unit Economics/i)).toBeInTheDocument());

    // Switch to Simulator
    fireEvent.click(screen.getAllByText("Customer Simulator")[0]);
    await waitFor(() => expect(screen.getByText("DLVSIM99")).toBeInTheDocument());
    fireEvent.click(screen.getByText("DLVSIM99"));

    await waitFor(() => expect(screen.getByText(/Delivery indicators are/i)).toBeInTheDocument());
    fireEvent.click(screen.getByRole("button", { name: "I want to pay online" }));
    await waitFor(() => expect(screen.getByText("Please confirm prepaid switch?")).toBeInTheDocument());

    // Simulate 503 error banner
    fireEvent.change(screen.getByLabelText("Customer message input"), { target: { value: "Trigger503" } });
    fireEvent.click(screen.getByLabelText("Send customer message"));
    await waitFor(() => expect(screen.getByText("TMS unavailable")).toBeInTheDocument());
  });

  it("covers STOP lock, multilingual simulator reply, address pincode error, and mobile back navigation", async () => {
    let optedOutState = false;
    fetchMock.mockImplementation((input: string | URL, init?: RequestInit) => {
      const url = String(input);
      if (url === "/api/auth/config") {
        return jsonResp({ demo_auth_enabled: true, enable_eval_hooks: true });
      }
      if (url === "/api/auth/me") {
        return jsonResp({
          id: "u2",
          tenant_id: "t1",
          email: "agent@dellivery.example",
          name: "Fatima Khan",
          role: "ndr_agent",
          demo_auth_enabled: true,
        });
      }
      if (url.startsWith("/api/ops/shipments?")) {
        return jsonResp({
          items: [
            {
              awb: "DLVADDR77",
              brand: "Mamaearth",
              customer_first_name: "Priya",
              phone_masked: "******4321",
              reason_code: "ADDRESS_ISSUE",
              language: "ta",
              conversation_id: "c-addr",
              conversation_status: optedOutState ? "opted_out" : "awaiting_reply",
              control_mode: optedOutState ? "locked" : "ai_active",
              assigned_operator: null,
              outcome_action: optedOutState ? "opt_out" : null,
              escalation_reason: null,
              has_inflight_write: false,
              pending_action_status: null,
              opted_out: optedOutState,
              cod_amount: 450,
              payment_mode: "COD",
              attempted_at: "2026-12-23T06:00:00Z",
              sla_deadline_at: "2026-12-23T06:30:00Z",
              last_activity_at: "2026-12-23T06:05:00Z",
            },
          ],
          page: 1,
          per_page: 25,
          total: 1,
          bucket_counts: {
            escalated: 0,
            ai_active: optedOutState ? 0 : 1,
            human_active: 0,
            pending_reconciliation: 0,
            rescued: 0,
            rto_opted_out: optedOutState ? 1 : 0,
            all: 1,
          },
        });
      }
      if (url === "/api/ops/shipments/DLVADDR77") {
        return jsonResp({
          shipment: {
            id: "s-addr",
            awb: "DLVADDR77",
            brand: "Mamaearth",
            customer_first_name: "Priya",
            phone_masked: "******4321",
            preferred_language: "ta",
            payment_mode: "COD",
            cod_amount: 450,
            tms_status: "NDR",
            final_delivery_status: "pending",
            opted_out: optedOutState,
            city: "Chennai",
            pincode: "600001",
            address: null,
            next_attempt: null,
            payment_link: null,
          },
          ndr: {
            ndr_id: "NDR77",
            reason_code: "ADDRESS_ISSUE",
            courier_remark: "Pin incomplete",
            attempt_no: 1,
            attempted_at: "2026-12-23T06:00:00Z",
            tms_status: "open",
            sla_deadline_at: "2026-12-23T06:30:00Z",
            first_contacted_at: "2026-12-23T06:01:00Z",
            resolved_at: null,
          },
          conversation: {
            id: "c-addr",
            status: optedOutState ? "opted_out" : "awaiting_reply",
            control_mode: optedOutState ? "locked" : "ai_active",
            assigned_user_id: null,
            assigned_operator: null,
            active_language: "ta",
            current_intent: null,
            outcome_action: optedOutState ? "opt_out" : null,
            structured_outcome: null,
            escalation_reason: null,
            opt_out_ack_sent: optedOutState,
            has_inflight_write: false,
            has_terminal_confirmed_write: optedOutState,
          },
          messages: [],
          tms_write_attempts: [],
          timeline: [],
        });
      }
      if (url === "/api/ops/shipments/DLVADDR77/reveal-phone") {
        return jsonResp({ awb: "DLVADDR77", phone: "9876544321" });
      }
      if (url.startsWith("/api/simulator/shipments")) {
        return jsonResp({ items: [] });
      }
      if (url === "/api/simulator/ndr") {
        return jsonResp({ awb: "DLVNEW88", ndr_id: "NDRNEW88", conversation_id: "c-new" });
      }
      if (url === "/api/simulator/conversations") {
        return jsonResp({
          conversation_id: "c-new",
          awb: "DLVNEW88",
          brand: "Wakefit",
          customer_first_name: "Kavya",
          phone_masked: "******7777",
          reason_code: "CUSTOMER_NOT_REACHABLE",
          cod_amount: 799,
          payment_mode: "COD",
          status: "awaiting_reply",
          control_mode: "ai_active",
          active_language: "ta",
          opted_out: false,
          channel_source: "simulator",
          delivery_telemetry_source: "simulated",
          messages: [],
          quick_replies: ["Morning"],
        });
      }
      if (url === "/api/simulator/conversations/c-new/messages") {
        const body = JSON.parse(String(init?.body || "{}"));
        const isStop = body.text === "STOP";
        return jsonResp({
          conversation_id: "c-new",
          status: isStop ? "opted_out" : "awaiting_reply",
          control_mode: isStop ? "locked" : "ai_active",
          active_language: "ta",
          opted_out: isStop,
          channel_source: "simulator",
          delivery_telemetry_source: "simulated",
          messages: [{ text: isStop ? "Opted out" : "தமிழ் பதில்" }],
          transcript: [
            {
              id: "mt1",
              direction: "inbound",
              sender_type: "customer",
              text: body.text,
              language: "ta",
              channel_source: "simulator",
              delivery_telemetry_source: "simulated",
              delivery_status: "delivered",
              created_at: "2026-12-23T06:10:00Z",
            },
            {
              id: "mt2",
              direction: "outbound",
              sender_type: "ai",
              text: isStop ? "நீங்கள் நிறுத்தப்பட்டுள்ளீர்கள்" : "தமிழ் பதில்",
              language: "ta",
              channel_source: "simulator",
              delivery_telemetry_source: "simulated",
              delivery_status: "sent",
              created_at: "2026-12-23T06:10:01Z",
            },
          ],
          quick_replies: [],
        });
      }
      return jsonResp({});
    });

    render(<App />);
    await waitFor(() => expect(screen.getAllByText("DLVADDR77").length).toBeGreaterThan(0));

    // Audited Phone Reveal works
    fireEvent.click(screen.getByRole("button", { name: /Reveal Phone/i }));
    await waitFor(() => expect(screen.getByText(/9876544321/)).toBeInTheDocument());

    // Manual Address modal validates 6-digit pincode locally before commit
    fireEvent.click(screen.getByRole("button", { name: /Update Address/i }));
    fireEvent.change(screen.getByLabelText(/Address Line 1/i), { target: { value: "Flat 12 Lotus" } });
    fireEvent.change(screen.getByLabelText(/Landmark/i), { target: { value: "Near Temple" } });
    fireEvent.change(screen.getByLabelText(/6-Digit Pincode/i), { target: { value: "60002" } });
    fireEvent.click(screen.getByRole("button", { name: /Review & Confirm/i }));
    await waitFor(() => expect(screen.getByText(/Pincode must be a 6-digit number/i)).toBeInTheDocument());
    fireEvent.click(screen.getByRole("button", { name: "Close modal" }));

    // Filter queue by bucket & reason
    fireEvent.click(screen.getByRole("button", { name: /Escalated \/ Needs Attention/i }));
    fireEvent.change(screen.getByLabelText("Filter by NDR reason"), { target: { value: "ADDRESS_ISSUE" } });
    await waitFor(() =>
      expect(fetchMock).toHaveBeenCalledWith(expect.stringContaining("reason_code=ADDRESS_ISSUE"), expect.anything())
    );

    // Responsive mobile nav & Back to Queue button are present in DOM
    expect(screen.getByRole("navigation", { name: "Mobile Navigation" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Back to Queue/i })).toBeInTheDocument();

    // Open Simulator -> create fresh sandbox NDR -> send Tamil message -> send STOP -> input locks!
    fireEvent.click(screen.getAllByText("Customer Simulator")[0]);
    await waitFor(() => expect(screen.getByText(/Create Fresh Sandbox NDR/i)).toBeInTheDocument());
    fireEvent.click(screen.getByRole("button", { name: "Create" }));
    await waitFor(() => expect(screen.getByLabelText("Customer message input")).toBeInTheDocument());

    fireEvent.change(screen.getByLabelText("Customer message input"), { target: { value: "நாளை மாலை அனுப்புங்கள்" } });
    fireEvent.click(screen.getByLabelText("Send customer message"));
    await waitFor(() => expect(screen.getByText("தமிழ் பதில்")).toBeInTheDocument());

    fireEvent.change(screen.getByLabelText("Customer message input"), { target: { value: "STOP" } });
    fireEvent.click(screen.getByLabelText("Send customer message"));
    await waitFor(() => expect(screen.getByLabelText("Customer message input")).toBeDisabled());
    expect(screen.getByPlaceholderText(/Opted out \(STOP\)/i)).toBeInTheDocument();
  });

  it("renders Admin System Health and Ops Head Metrics with brand & date filters", async () => {
    fetchMock.mockImplementation((input: string | URL) => {
      const url = String(input);
      if (url === "/api/auth/config") {
        return jsonResp({ demo_auth_enabled: true, enable_eval_hooks: true });
      }
      if (url === "/api/auth/me") {
        return jsonResp({
          id: "u3",
          tenant_id: "t1",
          email: "admin@dellivery.example",
          name: "Karan Patel",
          role: "admin",
          demo_auth_enabled: true,
        });
      }
      if (url === "/api/admin/health") {
        return jsonResp({
          checked_at: "2026-12-23T12:00:00Z",
          database: "connected",
          tms_reachable: true,
          tenant_id: "t1",
          tenant_name: "dellivery-pilot",
          has_active_tms_key: true,
          rate_limit: { ceiling_rpm: 25, high_used: 3, low_used: 1, cooldown_active: false },
          circuit_breaker: { state: "closed", consecutive_failures: 0, failure_threshold: 6, cooldown_remaining_seconds: 0 },
          worker: { alive: true, worker_id: "worker-1", last_heartbeat_at: "2026-12-23T11:59:55Z" },
          poller: { last_poll_at: "2026-12-23T11:59:50Z", poll_lag_seconds: 10, last_full_reconcile_at: "2026-12-23T11:30:00Z", interval_seconds: 60 },
          webhook: { registered: false, url: null, registered_at: null },
          queue: { pending_jobs: 2, leased_jobs: 0, failed_jobs: 0, pending_tms_writes: 1, pending_reconciliations: 0 },
          llm: { provider: "local", model: "deterministic-v1", status: "local_deterministic", configured: true, external_benchmarked: false },
          recent_errors: [],
        });
      }
      if (url === "/api/admin/poll-now") {
        return jsonResp({ fetched: 50, new_ndrs: 2 });
      }
      if (url.startsWith("/api/ops/metrics")) {
        return jsonResp({
          total_ndrs: 10,
          unique_shipments: 8,
          contacted: 9,
          contacted_shipments: 8,
          contacted_shipments_pct: 100,
          simulated_outbound_messages: 9,
          verified_provider_outbound_messages: 0,
          sla_30m_count: 9,
          sla_30m_pct: 90,
          resolved: 5,
          resolved_shipments: 5,
          rescued_shipments: 4,
          rescue_rate_pct: 50,
          rto_shipments: 1,
          rto_rate_pct: 12.5,
          opted_out_shipments: 0,
          reattempts_scheduled: 2,
          reattempts_awaiting_outcome: 2,
          reattempts_delivered: 0,
          reattempts_failed: 0,
          reattempt_success_pct: null,
          median_resolution_minutes: 14.5,
          median_handling_minutes: 8.2,
          human_takeover_count: 1,
          pending_cases: 3,
          llm_input_tokens: 450,
          llm_output_tokens: 120,
          actual_llm_cost_inr: 0.0,
          actual_simulator_messaging_cost_inr: 0.0,
          projected_wa_cost_inr: 0.6,
          infra_cost_inr: 0.04,
          other_ops_cost_inr: 0.0,
          total_actual_cost_inr: 0.04,
          total_cost_inr: 0.64,
          cost_per_rescued_shipment_inr: 0.16,
          cost_threshold_inr: 10,
          estimated_rto_savings_min_inr: 600,
          estimated_rto_savings_max_inr: 800,
          estimated_roi_min_pct: 93650,
          estimated_roi_max_pct: 124900,
          counterfactual_assumption: "Estimated ₹150–₹200 two-way RTO freight avoided.",
          external_llm_benchmarked: false,
          active_llm_provider: "local",
          active_llm_model: "deterministic-v1",
          baselines: {
            client_rto_baseline_pct: 31.0,
            baseline_verified: false,
            baseline_note: "Provisional reference only.",
            target_rto_pct: 24.0,
            target_reattempt_success_pct: 70.0,
            target_median_resolution_minutes: 120.0,
            target_cost_per_rescue_inr: 10.0,
          },
          available_brands: ["boAt", "Wakefit"],
          brand_breakdown: [
            {
              brand: "boAt",
              total_ndrs: 6,
              unique_shipments: 5,
              contacted_shipments: 5,
              rescued_shipments: 3,
              rto_shipments: 0,
              rescue_rate_pct: 60,
              rto_rate_pct: 0,
              sla_30m_pct: 100,
              cost_per_rescued_shipment_inr: 0.16,
              median_resolution_minutes: 12.0,
            },
          ],
        });
      }
      return jsonResp({});
    });

    render(<App />);
    // Admin lands on System & Audit
    await waitFor(() => expect(screen.getByText(/System Health & Audit/i)).toBeInTheDocument());
    expect(screen.getByText(/Worker Active/i)).toBeInTheDocument();
    expect(screen.getByText(/Poll lag: 10s/i)).toBeInTheDocument();
    expect(screen.getByText(/local \(local_deterministic\)/i)).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /Poll TMS Now/i }));
    await waitFor(() => expect(screen.getByText(/Poll complete: fetched 50 NDRs \(2 new\)/i)).toBeInTheDocument());

    // Switch to Metrics & Cost tab and test brand filtering
    fireEvent.click(screen.getAllByText("Metrics & Cost")[0]);
    await waitFor(() => expect(screen.getByText(/Unverified Sandbox Cohort/i)).toBeInTheDocument());
    expect(screen.getByText(/450 \/ 120/)).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("Filter metrics by brand"), { target: { value: "boAt" } });
    await waitFor(() =>
      expect(fetchMock).toHaveBeenCalledWith(expect.stringContaining("/api/ops/metrics?brand=boAt"), expect.anything())
    );
  });
});
