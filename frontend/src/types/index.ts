export type UserRole = "ops_head" | "ndr_agent" | "admin";

export interface AuthUser {
  id: string;
  tenant_id: string;
  email: string;
  name: string;
  role: UserRole;
  demo_auth_enabled: boolean;
}

export type QueueBucket =
  | "escalated"
  | "ai_active"
  | "human_active"
  | "pending_reconciliation"
  | "rescued"
  | "rto_opted_out"
  | "all";

export interface QueueItem {
  awb: string;
  brand: string;
  customer_first_name: string;
  phone_masked: string;
  reason_code: string;
  language: string;
  conversation_id: string | null;
  conversation_status: string;
  control_mode: string;
  assigned_operator: string | null;
  outcome_action: string | null;
  escalation_reason: string | null;
  has_inflight_write: boolean;
  pending_action_status: string | null;
  opted_out: boolean;
  cod_amount: number;
  payment_mode: string;
  attempted_at: string;
  sla_deadline_at: string;
  last_activity_at: string;
}

export interface OpsShipmentsResponse {
  items: QueueItem[];
  page: number;
  per_page: number;
  total: number;
  bucket_counts: Record<QueueBucket, number>;
}

export interface ChatMessage {
  id: string;
  direction: "outbound" | "inbound";
  sender_type: "ai" | "customer" | "operator" | "system";
  operator_id?: string | null;
  text: string;
  language: string;
  channel_source: string;
  delivery_telemetry_source: "simulated" | "provider_webhook";
  delivery_status: string;
  created_at: string;
}

export interface TmsWriteAttemptItem {
  id: string;
  action_type: string;
  status: string;
  http_status: number | null;
  retry_count: number;
  claim_owner: string;
  last_error: string | null;
  created_at: string;
  updated_at: string;
}

export interface TimelineEventItem {
  id: string;
  event_type: string;
  actor_type: string;
  actor_id: string | null;
  actor_role: string | null;
  metadata: Record<string, unknown>;
  created_at: string;
}

export interface ShipmentDetailResponse {
  shipment: {
    id: string;
    awb: string;
    brand: string;
    customer_first_name: string;
    phone_masked: string;
    preferred_language: string | null;
    payment_mode: string;
    cod_amount: number;
    tms_status: string;
    final_delivery_status: string;
    opted_out: boolean;
    city: string | null;
    pincode: string | null;
    address: Record<string, unknown> | null;
    next_attempt: { date?: string; slot?: string } | null;
    payment_link: string | null;
  };
  ndr: {
    ndr_id: string;
    reason_code: string;
    courier_remark: string | null;
    attempt_no: number;
    attempted_at: string;
    tms_status: string;
    sla_deadline_at: string;
    first_contacted_at: string | null;
    resolved_at: string | null;
  } | null;
  conversation: {
    id: string;
    status: string;
    control_mode: string;
    assigned_user_id: string | null;
    assigned_operator: string | null;
    active_language: string;
    current_intent: string | null;
    outcome_action: string | null;
    structured_outcome: Record<string, unknown> | null;
    escalation_reason: string | null;
    opt_out_ack_sent: boolean;
    has_inflight_write: boolean;
    has_terminal_confirmed_write: boolean;
  } | null;
  messages: ChatMessage[];
  tms_write_attempts: TmsWriteAttemptItem[];
  timeline: TimelineEventItem[];
}

export interface OpsMetrics {
  total_ndrs: number;
  unique_shipments: number;
  contacted: number;
  contacted_ndrs?: number;
  contacted_shipments?: number;
  contacted_shipments_pct?: number;
  simulated_outbound_messages?: number;
  verified_provider_outbound_messages?: number;
  sla_30m_count?: number;
  sla_30m_pct: number;
  resolved: number;
  resolved_shipments?: number;
  rescued_shipments: number;
  rescue_rate_pct: number;
  rto_shipments: number;
  rto_rate_pct: number;
  opted_out_shipments?: number;
  reattempts_scheduled: number;
  reattempts_awaiting_outcome: number;
  reattempts_delivered: number;
  reattempts_failed: number;
  reattempt_success_pct: number | null;
  median_resolution_minutes: number | null;
  median_handling_minutes?: number | null;
  human_takeover_count: number;
  pending_cases: number;
  llm_input_tokens?: number;
  llm_output_tokens?: number;
  actual_llm_cost_inr: number;
  actual_simulator_messaging_cost_inr?: number;
  projected_wa_cost_inr: number;
  infra_cost_inr: number;
  other_ops_cost_inr?: number;
  total_actual_cost_inr?: number;
  total_cost_inr: number;
  cost_per_rescued_shipment_inr: number | null;
  cost_threshold_inr: number;
  estimated_rto_savings_min_inr: number;
  estimated_rto_savings_max_inr: number;
  estimated_roi_min_pct?: number | null;
  estimated_roi_max_pct?: number | null;
  counterfactual_assumption?: string;
  external_llm_benchmarked?: boolean;
  active_llm_provider?: string;
  active_llm_model?: string;
  baselines?: {
    client_rto_baseline_pct: number;
    baseline_verified: boolean;
    baseline_note: string;
    target_rto_pct: number;
    target_reattempt_success_pct: number;
    target_median_resolution_minutes: number;
    target_cost_per_rescue_inr: number;
  };
  available_brands?: string[];
  brand_breakdown: Array<{
    brand: string;
    total_ndrs: number;
    unique_shipments: number;
    contacted_shipments?: number;
    rescued_shipments: number;
    rto_shipments: number;
    rescue_rate_pct: number;
    rto_rate_pct?: number;
    sla_30m_pct: number;
    cost_per_rescued_shipment_inr?: number | null;
    median_resolution_minutes?: number | null;
  }>;
}

export interface SimulatorShipmentItem {
  awb: string;
  brand: string;
  customer_first_name: string;
  phone_masked: string;
  preferred_language: string | null;
  cod_amount: number;
  payment_mode: string;
  tms_status: string;
  opted_out: boolean;
  reason_code: string | null;
  conversation_id: string | null;
  conversation_status: string | null;
  control_mode: string | null;
}

export interface SimulatorConversationResponse {
  conversation_id: string;
  awb: string;
  brand: string;
  customer_first_name: string;
  phone_masked: string;
  reason_code: string;
  cod_amount: number;
  payment_mode: string;
  status: string;
  control_mode: string;
  active_language: string;
  opted_out: boolean;
  channel_source: string;
  delivery_telemetry_source: "simulated";
  messages: ChatMessage[];
  quick_replies: string[];
}

export interface AdminHealthResponse {
  checked_at?: string;
  database: string;
  tms_reachable: boolean;
  tms_error?: string | null;
  tenant_id: string;
  tenant_name: string;
  has_active_tms_key: boolean;
  rate_limit: {
    ceiling_rpm: number;
    high_used: number;
    low_used: number;
    cooldown_active: boolean;
    retry_after_until?: string | null;
  };
  circuit_breaker?: {
    state: string;
    consecutive_failures: number;
    failure_threshold: number;
    cooldown_remaining_seconds: number;
  };
  worker?: {
    alive: boolean;
    worker_id: string | null;
    last_heartbeat_at: string | null;
  };
  poller?: {
    last_poll_at: string | null;
    poll_lag_seconds: number | null;
    last_full_reconcile_at: string | null;
    interval_seconds: number;
  };
  webhook: {
    registered: boolean;
    url: string | null;
    registered_at: string | null;
  };
  queue: {
    pending_jobs: number;
    leased_jobs?: number;
    failed_jobs?: number;
    pending_tms_writes?: number;
    pending_reconciliations: number;
  };
  llm?: {
    provider: string;
    model: string;
    status: string;
    configured: boolean;
    external_benchmarked: boolean;
  };
  recent_errors: Array<{
    id: string;
    action_type: string;
    status: string;
    http_status: number | null;
    error: string | null;
    updated_at: string;
  }>;
}
