import type {
  AdminHealthResponse,
  AuthUser,
  OpsMetrics,
  OpsShipmentsResponse,
  ShipmentDetailResponse,
  SimulatorConversationResponse,
  SimulatorShipmentItem,
} from "../types";

export class ApiError extends Error {
  status: number;
  detail: string;

  constructor(status: number, detail: string) {
    super(detail);
    this.status = status;
    this.detail = detail;
  }
}

function getCookie(name: string): string {
  if (typeof document === "undefined") return "";
  const match = document.cookie
    .split("; ")
    .find((row) => row.startsWith(`${name}=`));
  return match ? decodeURIComponent(match.split("=")[1] || "") : "";
}

async function apiRequest<T>(path: string, init: RequestInit = {}): Promise<T> {
  const method = (init.method || "GET").toUpperCase();
  const headers: Record<string, string> = {
    ...(init.headers as Record<string, string> | undefined),
  };
  if (init.body && !headers["Content-Type"]) {
    headers["Content-Type"] = "application/json";
  }
  if (["POST", "PUT", "PATCH", "DELETE"].includes(method)) {
    const csrf = getCookie("accio_csrf");
    if (csrf) {
      headers["X-CSRF-Token"] = csrf;
    }
  }

  const res = await fetch(path, {
    ...init,
    method,
    headers,
    credentials: "include",
  });

  if (!res.ok) {
    let detail = `HTTP ${res.status}`;
    try {
      const payload = await res.json();
      detail = payload.detail || payload.message || detail;
    } catch {
      // ignore JSON parse errors
    }
    throw new ApiError(res.status, detail);
  }
  return (await res.json()) as T;
}

export const authApi = {
  config: () => apiRequest<{ demo_auth_enabled: boolean; enable_eval_hooks: boolean }>("/api/auth/config"),
  me: () => apiRequest<AuthUser>("/api/auth/me"),
  loginPassword: (email: string, password: string) =>
    apiRequest<AuthUser>("/api/auth/login", {
      method: "POST",
      body: JSON.stringify({ email, password }),
    }),
  loginDemo: (demo_role: "ops_head" | "ndr_agent" | "admin") =>
    apiRequest<AuthUser>("/api/auth/login", {
      method: "POST",
      body: JSON.stringify({ demo_role }),
    }),
  logout: () => apiRequest<{ ok: boolean }>("/api/auth/logout", { method: "POST" }),
};

export interface OpsShipmentQuery {
  queue_bucket?: string;
  awb?: string;
  brand?: string;
  reason_code?: string;
  language?: string;
  status?: string;
  date_from?: string;
  date_to?: string;
  page?: number;
  per_page?: number;
}

export const opsApi = {
  listShipments: (query: OpsShipmentQuery) => {
    const params = new URLSearchParams();
    Object.entries(query).forEach(([k, v]) => {
      if (v !== undefined && v !== null && String(v).trim() !== "") {
        params.set(k, String(v));
      }
    });
    return apiRequest<OpsShipmentsResponse>(`/api/ops/shipments?${params.toString()}`);
  },
  getShipment: (awb: string) =>
    apiRequest<ShipmentDetailResponse>(`/api/ops/shipments/${encodeURIComponent(awb)}`),
  revealPhone: (awb: string) =>
    apiRequest<{ awb: string; phone: string }>(
      `/api/ops/shipments/${encodeURIComponent(awb)}/reveal-phone`,
      { method: "POST" }
    ),
  takeover: (conversationId: string) =>
    apiRequest<{
      conversation_id: string;
      control_mode: string;
      assigned_user_id: string;
      cancelled_jobs: number;
      cancelled_pending_writes: number;
      active_write_in_progress: boolean;
    }>(`/api/ops/conversations/${encodeURIComponent(conversationId)}/takeover`, {
      method: "POST",
    }),
  resume: (conversationId: string, context_summary: string) =>
    apiRequest<{ conversation_id: string; control_mode: string; status: string }>(
      `/api/ops/conversations/${encodeURIComponent(conversationId)}/resume`,
      {
        method: "POST",
        body: JSON.stringify({ confirm: true, context_summary }),
      }
    ),
  sendOperatorMessage: (conversationId: string, text: string) =>
    apiRequest<{ id: string; text: string; created_at: string }>(
      `/api/ops/conversations/${encodeURIComponent(conversationId)}/messages`,
      {
        method: "POST",
        body: JSON.stringify({ text }),
      }
    ),
  escalate: (conversationId: string, reason: string) =>
    apiRequest<{ conversation_id: string; status: string }>(
      `/api/ops/conversations/${encodeURIComponent(conversationId)}/escalate`,
      {
        method: "POST",
        body: JSON.stringify({ reason }),
      }
    ),
  manualAction: (awb: string, action: string, body: Record<string, unknown>) =>
    apiRequest<{
      awb: string;
      action: string;
      write_status: string;
      payment_link: string | null;
      final_status: string;
    }>(`/api/ops/shipments/${encodeURIComponent(awb)}/actions/${action}`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  metrics: (filters?: { brand?: string; date_from?: string; date_to?: string }) => {
    const params = new URLSearchParams();
    if (filters?.brand) params.set("brand", filters.brand);
    if (filters?.date_from) params.set("date_from", filters.date_from);
    if (filters?.date_to) params.set("date_to", filters.date_to);
    const qs = params.toString();
    return apiRequest<OpsMetrics>(qs ? `/api/ops/metrics?${qs}` : "/api/ops/metrics");
  },
};

export const simulatorApi = {
  searchShipments: (q = "") =>
    apiRequest<{ items: SimulatorShipmentItem[] }>(
      `/api/simulator/shipments?q=${encodeURIComponent(q)}`
    ),
  openConversation: (awb: string) =>
    apiRequest<SimulatorConversationResponse>("/api/simulator/conversations", {
      method: "POST",
      body: JSON.stringify({ awb }),
    }),
  sendMessage: (conversationId: string, text: string) =>
    apiRequest<{
      conversation_id: string;
      status: string;
      control_mode: string;
      active_language: string;
      opted_out: boolean;
      channel_source: string;
      delivery_telemetry_source: "simulated";
      messages: Array<{ text: string }>;
      transcript: SimulatorConversationResponse["messages"];
      quick_replies: string[];
    }>(`/api/simulator/conversations/${encodeURIComponent(conversationId)}/messages`, {
      method: "POST",
      body: JSON.stringify({ text }),
    }),
  createSandboxNdr: (payload: {
    reason_code: string;
    language: string;
    customer_name: string;
  }) =>
    apiRequest<{ awb: string; ndr_id: string; conversation_id: string | null }>(
      "/api/simulator/ndr",
      { method: "POST", body: JSON.stringify({ ...payload, auto_start: true }) }
    ),
};

export const adminApi = {
  health: () => apiRequest<AdminHealthResponse>("/api/admin/health"),
  pollNow: () =>
    apiRequest<{ fetched: number; new_ndrs: number }>("/api/admin/poll-now", {
      method: "POST",
    }),
  registerWebhook: (url: string) =>
    apiRequest<{ registered: boolean; webhook_url: string; registered_at: string }>(
      "/api/admin/register-webhook",
      { method: "POST", body: JSON.stringify({ url }) }
    ),
  provisionOrRotateTenant: (payload: {
    name?: string;
    rotate_existing_tenant?: boolean;
    api_key?: string;
  }) =>
    apiRequest<{ tenant_id: string; credential_id: string; tms_tenant: string }>(
      "/api/admin/tenants",
      { method: "POST", body: JSON.stringify(payload) }
    ),
};
