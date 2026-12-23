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
});
