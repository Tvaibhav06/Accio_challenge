import React, { useCallback, useEffect, useState } from "react";
import { AlertTriangle, CheckCircle2, Info, RefreshCw } from "lucide-react";
import { ApiError, opsApi } from "../services/api";
import type { OpsMetrics } from "../types";

interface MetricsProps {
  refreshSignal: number;
}

export const Metrics: React.FC<MetricsProps> = ({ refreshSignal }) => {
  const [data, setData] = useState<OpsMetrics | null>(null);
  const [brandFilter, setBrandFilter] = useState("");
  const [dateFrom, setDateFrom] = useState("");
  const [dateTo, setDateTo] = useState("");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setError(null);
    try {
      const m = await opsApi.metrics({
        brand: brandFilter || undefined,
        date_from: dateFrom || undefined,
        date_to: dateTo || undefined,
      });
      setData(m);
    } catch (err) {
      setError(err instanceof ApiError ? err.detail : "Failed to load metrics");
    } finally {
      setLoading(false);
    }
  }, [brandFilter, dateFrom, dateTo]);

  useEffect(() => {
    void load();
  }, [load, refreshSignal]);

  if (loading && !data) {
    return <div className="p-6 text-sm text-slate-500 dark:text-neutral-400">Loading operational metrics...</div>;
  }

  if (error && !data) {
    return (
      <div className="p-6">
        <div className="rounded border border-rose-200 dark:border-rose-700 bg-rose-50 dark:bg-rose-950 px-4 py-3 text-sm text-rose-800 dark:text-rose-200">
          {error}
        </div>
      </div>
    );
  }

  if (!data) return null;

  const overCostThreshold =
    data.cost_per_rescued_shipment_inr !== null &&
    data.cost_per_rescued_shipment_inr > data.cost_threshold_inr;

  const contactedShipments = data.contacted_shipments ?? data.contacted;
  const contactedPct =
    data.contacted_shipments_pct ??
    (data.unique_shipments ? Number(((contactedShipments / data.unique_shipments) * 100).toFixed(2)) : 0);
  const resolvedShipments = data.resolved_shipments ?? data.resolved;

  return (
    <div className="p-4 lg:p-6 max-w-7xl w-full mx-auto space-y-5">
      {/* Header & Filters */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="text-base font-semibold text-slate-900 dark:text-white">
            Operations & Unit Economics
          </h2>
          <p className="text-xs text-slate-500 dark:text-neutral-400">
            Live PostgreSQL metrics — strict event vs. shipment denominators; simulated messages separated from verified provider delivery.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <select
            aria-label="Filter metrics by brand"
            value={brandFilter}
            onChange={(e) => setBrandFilter(e.target.value)}
            className="rounded border border-slate-300 dark:border-neutral-700 bg-white dark:bg-black px-2.5 py-1.5 text-xs text-slate-900 dark:text-white"
          >
            <option value="">All Brands</option>
            {(data.available_brands || []).map((b) => (
              <option key={b} value={b}>
                {b}
              </option>
            ))}
          </select>

          <input
            type="date"
            aria-label="Metrics date from"
            value={dateFrom}
            onChange={(e) => setDateFrom(e.target.value)}
            className="rounded border border-slate-300 dark:border-neutral-700 bg-white dark:bg-black px-2 py-1.5 text-xs text-slate-900 dark:text-white"
          />
          <input
            type="date"
            aria-label="Metrics date to"
            value={dateTo}
            onChange={(e) => setDateTo(e.target.value)}
            className="rounded border border-slate-300 dark:border-neutral-700 bg-white dark:bg-black px-2 py-1.5 text-xs text-slate-900 dark:text-white"
          />

          <button
            type="button"
            onClick={() => void load()}
            className="inline-flex items-center gap-1.5 rounded border border-slate-200 dark:border-neutral-700 bg-white dark:bg-[#0a0a0a] px-3 py-1.5 text-xs font-medium text-slate-700 dark:text-white hover:bg-slate-50 dark:hover:bg-neutral-900"
          >
            <RefreshCw className="w-3.5 h-3.5" />
            Refresh
          </button>
        </div>
      </div>

      {/* Primary KPI Grid */}
      <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
        <MetricCard
          label="Total NDRs / Shipments"
          value={`${data.total_ndrs} / ${data.unique_shipments}`}
          sub="Event-level vs. Shipment denominator"
        />
        <MetricCard
          label="Contacted Shipments"
          value={`${contactedShipments} (${contactedPct}%)`}
          sub={`30m Event SLA: ${data.sla_30m_pct}% (${data.sla_30m_count ?? data.contacted}/${data.total_ndrs})`}
        />
        <MetricCard
          label="Rescued Shipments"
          value={String(data.rescued_shipments)}
          sub={`Shipment Rescue Rate: ${data.rescue_rate_pct}%`}
          accent="emerald"
        />
        <MetricCard
          label="Confirmed RTO Rate"
          value={`${data.rto_rate_pct}%`}
          sub={`${data.rto_shipments} RTO · ${data.opted_out_shipments ?? 0} opted out`}
        />
        <MetricCard
          label="Reattempt Success"
          value={data.reattempt_success_pct !== null ? `${data.reattempt_success_pct}%` : "Awaiting delivery"}
          sub={`${data.reattempts_scheduled} scheduled · ${data.reattempts_awaiting_outcome} pending · ${data.reattempts_delivered} delivered`}
        />
        <MetricCard
          label="Resolution / Handling"
          value={data.median_resolution_minutes !== null ? `${data.median_resolution_minutes}m` : "—"}
          sub={`Handling: ${data.median_handling_minutes != null ? `${data.median_handling_minutes}m` : "—"} · ${resolvedShipments} resolved`}
        />
        <MetricCard
          label="Human Takeovers / Pending"
          value={`${data.human_takeover_count} / ${data.pending_cases}`}
          sub={`Sim outbound: ${data.simulated_outbound_messages ?? 0} · BSP: ${data.verified_provider_outbound_messages ?? 0}`}
        />
        <MetricCard
          label="Cost / Rescued Shipment"
          value={data.cost_per_rescued_shipment_inr !== null ? `₹${data.cost_per_rescued_shipment_inr}` : "—"}
          sub={`Target ≤ ₹${data.cost_threshold_inr} · Avoided RTO: ₹${data.estimated_rto_savings_min_inr}–₹${data.estimated_rto_savings_max_inr}`}
          accent={overCostThreshold ? "amber" : "emerald"}
        />
      </div>

      {/* Provisional Baseline & Target Context */}
      {data.baselines && (
        <div className="rounded-md border border-slate-200 dark:border-neutral-800 bg-white dark:bg-[#0a0a0a] p-3.5 text-xs flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-start gap-2 max-w-3xl">
            <Info className="w-4 h-4 shrink-0 mt-0.5 text-amber-600 dark:text-amber-400" />
            <div className="text-slate-600 dark:text-neutral-300">
              <strong className="text-slate-900 dark:text-white">
                Baseline Comparison (Provisional — {data.baselines.baseline_verified ? "Verified" : "Unverified Sandbox Cohort"}):
              </strong>{" "}
              {data.baselines.baseline_note}
            </div>
          </div>
          <div className="flex flex-wrap gap-2 font-mono text-[11px] text-slate-700 dark:text-neutral-300">
            <span className="px-2 py-0.5 rounded border border-slate-200 dark:border-neutral-800">
              Ref RTO: {data.baselines.client_rto_baseline_pct}% → &lt;{data.baselines.target_rto_pct}%
            </span>
            <span className="px-2 py-0.5 rounded border border-slate-200 dark:border-neutral-800">
              Target Reattempt: &gt;{data.baselines.target_reattempt_success_pct}%
            </span>
            <span className="px-2 py-0.5 rounded border border-slate-200 dark:border-neutral-800">
              Target Resolve: &lt;{data.baselines.target_median_resolution_minutes}m
            </span>
          </div>
        </div>
      )}

      {/* Unit Economics & Brand Analytics */}
      <div className="grid grid-cols-1 lg:grid-cols-12 gap-4">
        <div className="lg:col-span-5 bg-white dark:bg-[#0a0a0a] border border-slate-200 dark:border-neutral-800 rounded-md p-4 space-y-3">
          <div className="flex items-center justify-between">
            <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-600 dark:text-neutral-400">
              Unit Economics & Cost Metering
            </h3>
            {overCostThreshold ? (
              <span className="inline-flex items-center gap-1 text-[11px] font-medium text-amber-700 dark:text-amber-300">
                <AlertTriangle className="w-3.5 h-3.5" /> Exceeds ₹{data.cost_threshold_inr} target
              </span>
            ) : (
              <span className="inline-flex items-center gap-1 text-[11px] font-medium text-emerald-700 dark:text-emerald-400">
                <CheckCircle2 className="w-3.5 h-3.5" /> Within ₹{data.cost_threshold_inr} threshold
              </span>
            )}
          </div>

          <dl className="divide-y divide-slate-100 dark:divide-neutral-800 text-xs">
            <div className="py-1.5 flex justify-between">
              <dt className="text-slate-500 dark:text-neutral-400">Active LLM Engine</dt>
              <dd className="font-mono text-slate-900 dark:text-white">
                {data.active_llm_provider || "local"} / {data.active_llm_model || "deterministic-v1"}{" "}
                {!data.external_llm_benchmarked && (
                  <span className="text-amber-700 dark:text-amber-400">(ext benchmark pending)</span>
                )}
              </dd>
            </div>
            <div className="py-1.5 flex justify-between">
              <dt className="text-slate-500 dark:text-neutral-400">LLM Tokens (In / Out)</dt>
              <dd className="font-mono text-slate-900 dark:text-white">
                {(data.llm_input_tokens ?? 0).toLocaleString()} / {(data.llm_output_tokens ?? 0).toLocaleString()}
              </dd>
            </div>
            <div className="py-1.5 flex justify-between">
              <dt className="text-slate-500 dark:text-neutral-400">Actual LLM Expenditure</dt>
              <dd className="font-mono text-slate-900 dark:text-white">₹{data.actual_llm_cost_inr.toFixed(4)}</dd>
            </div>
            <div className="py-1.5 flex justify-between">
              <dt className="text-slate-500 dark:text-neutral-400">Actual Simulator Messaging Spend</dt>
              <dd className="font-mono text-slate-900 dark:text-white">₹{(data.actual_simulator_messaging_cost_inr ?? 0).toFixed(2)}</dd>
            </div>
            <div className="py-1.5 flex justify-between">
              <dt className="text-slate-500 dark:text-neutral-400">Projected WhatsApp BSP Cost</dt>
              <dd className="font-mono text-slate-900 dark:text-white">₹{data.projected_wa_cost_inr.toFixed(2)}</dd>
            </div>
            <div className="py-1.5 flex justify-between">
              <dt className="text-slate-500 dark:text-neutral-400">Infrastructure + Other Ops Cost</dt>
              <dd className="font-mono text-slate-900 dark:text-white">
                ₹{data.infra_cost_inr.toFixed(4)} + ₹{(data.other_ops_cost_inr ?? 0).toFixed(2)}
              </dd>
            </div>
            <div className="py-1.5 flex justify-between font-semibold">
              <dt className="text-slate-800 dark:text-neutral-200">Total Cost (Actual / Projected)</dt>
              <dd className="font-mono text-slate-900 dark:text-white">
                ₹{(data.total_actual_cost_inr ?? data.actual_llm_cost_inr).toFixed(2)} / ₹{data.total_cost_inr.toFixed(2)}
              </dd>
            </div>
            <div className="py-1.5 flex justify-between">
              <dt className="text-slate-500 dark:text-neutral-400">Estimated RTO Savings & ROI</dt>
              <dd className="font-mono text-emerald-700 dark:text-emerald-400">
                ₹{data.estimated_rto_savings_min_inr}–₹{data.estimated_rto_savings_max_inr}
                {data.estimated_roi_min_pct != null && ` (${data.estimated_roi_min_pct}%–${data.estimated_roi_max_pct}% ROI)`}
              </dd>
            </div>
          </dl>

          {data.counterfactual_assumption && (
            <p className="text-[11px] text-slate-500 dark:text-neutral-400 pt-1">
              {data.counterfactual_assumption}
            </p>
          )}
        </div>

        {/* Brand Breakdown */}
        <div className="lg:col-span-7 bg-white dark:bg-[#0a0a0a] border border-slate-200 dark:border-neutral-800 rounded-md p-4">
          <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-600 dark:text-neutral-400 mb-3">
            Brand Performance (Shipment-Level Rescue & RTO)
          </h3>
          {data.brand_breakdown.length === 0 ? (
            <div className="text-xs text-slate-500 dark:text-neutral-400 py-6 text-center">No NDR records match current filters.</div>
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full text-xs text-left">
                <thead className="border-b border-slate-200 dark:border-neutral-800 text-slate-500 dark:text-neutral-400">
                  <tr>
                    <th className="py-1.5 font-medium">Brand</th>
                    <th className="py-1.5 font-medium text-right">NDRs</th>
                    <th className="py-1.5 font-medium text-right">Shipments</th>
                    <th className="py-1.5 font-medium text-right">Rescued</th>
                    <th className="py-1.5 font-medium text-right">Rescue %</th>
                    <th className="py-1.5 font-medium text-right">RTO %</th>
                    <th className="py-1.5 font-medium text-right">30m SLA</th>
                    <th className="py-1.5 font-medium text-right">Cost/Rescue</th>
                    <th className="py-1.5 font-medium text-right">Med Resolve</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100 dark:divide-neutral-800">
                  {data.brand_breakdown.map((b) => (
                    <tr key={b.brand}>
                      <td className="py-2 font-medium text-slate-900 dark:text-white">{b.brand}</td>
                      <td className="py-2 text-right font-mono">{b.total_ndrs}</td>
                      <td className="py-2 text-right font-mono">{b.unique_shipments}</td>
                      <td className="py-2 text-right font-mono text-emerald-700 dark:text-emerald-400">{b.rescued_shipments}</td>
                      <td className="py-2 text-right font-mono">{b.rescue_rate_pct}%</td>
                      <td className="py-2 text-right font-mono">{b.rto_rate_pct ?? 0}%</td>
                      <td className="py-2 text-right font-mono">{b.sla_30m_pct}%</td>
                      <td className="py-2 text-right font-mono">
                        {b.cost_per_rescued_shipment_inr != null ? `₹${b.cost_per_rescued_shipment_inr}` : "—"}
                      </td>
                      <td className="py-2 text-right font-mono">
                        {b.median_resolution_minutes != null ? `${b.median_resolution_minutes}m` : "—"}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      </div>
    </div>
  );
};

const MetricCard: React.FC<{
  label: string;
  value: string;
  sub: string;
  accent?: "emerald" | "amber";
}> = ({ label, value, sub, accent }) => {
  const valCls =
    accent === "emerald"
      ? "text-emerald-700 dark:text-emerald-400"
      : accent === "amber"
      ? "text-amber-700 dark:text-amber-400"
      : "text-slate-900 dark:text-white";
  return (
    <div className="bg-white dark:bg-[#0a0a0a] border border-slate-200 dark:border-neutral-800 rounded-md p-3.5">
      <div className="text-[11px] font-medium text-slate-500 dark:text-neutral-400 uppercase tracking-wide">{label}</div>
      <div className={`mt-1 text-xl font-semibold tabular-nums ${valCls}`}>{value}</div>
      <div className="mt-1 text-[11px] text-slate-500 dark:text-neutral-400 truncate" title={sub}>{sub}</div>
    </div>
  );
};
