import React, { useCallback, useEffect, useState } from "react";
import { AlertTriangle, CheckCircle2, RefreshCw } from "lucide-react";
import { ApiError, opsApi } from "../services/api";
import type { OpsMetrics } from "../types";

interface MetricsProps {
  refreshSignal: number;
}

export const Metrics: React.FC<MetricsProps> = ({ refreshSignal }) => {
  const [data, setData] = useState<OpsMetrics | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setError(null);
    try {
      const m = await opsApi.metrics();
      setData(m);
    } catch (err) {
      setError(err instanceof ApiError ? err.detail : "Failed to load metrics");
    } finally {
      setLoading(false);
    }
  }, []);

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

  return (
    <div className="p-4 lg:p-6 max-w-7xl w-full mx-auto space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="text-base font-semibold text-slate-900 dark:text-white">
            Operations & Unit Economics
          </h2>
          <p className="text-xs text-slate-500 dark:text-neutral-400">
            Live PostgreSQL metrics — strict TMS-confirmed rescue denominator; simulated chat telemetry excluded from provider delivery metrics.
          </p>
        </div>
        <button
          type="button"
          onClick={() => void load()}
          className="inline-flex items-center gap-1.5 rounded border border-slate-200 dark:border-neutral-700 bg-white dark:bg-[#0a0a0a] px-3 py-1.5 text-xs font-medium text-slate-700 dark:text-white hover:bg-slate-50 dark:hover:bg-neutral-900"
        >
          <RefreshCw className="w-3.5 h-3.5" />
          Refresh
        </button>
      </div>

      {/* Primary KPI Grid */}
      <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
        <MetricCard label="Total NDR Events" value={String(data.total_ndrs)} sub={`${data.unique_shipments} unique shipments`} />
        <MetricCard label="Contacted" value={String(data.contacted)} sub={`30m SLA: ${data.sla_30m_pct}%`} />
        <MetricCard label="Rescued Shipments" value={String(data.rescued_shipments)} sub={`Rescue Rate: ${data.rescue_rate_pct}%`} accent="emerald" />
        <MetricCard label="Shipment RTO Rate" value={`${data.rto_rate_pct}%`} sub={`${data.rto_shipments} confirmed RTOs`} />
        <MetricCard
          label="Reattempt Success"
          value={data.reattempt_success_pct !== null ? `${data.reattempt_success_pct}%` : "Awaiting delivery"}
          sub={`${data.reattempts_scheduled} scheduled · ${data.reattempts_awaiting_outcome} pending`}
        />
        <MetricCard
          label="Median Resolution"
          value={data.median_resolution_minutes !== null ? `${data.median_resolution_minutes}m` : "—"}
          sub={`${data.resolved} resolved total`}
        />
        <MetricCard label="Human Takeovers" value={String(data.human_takeover_count)} sub={`${data.pending_cases} pending cases`} />
        <MetricCard
          label="Cost / Rescued Shipment"
          value={data.cost_per_rescued_shipment_inr !== null ? `₹${data.cost_per_rescued_shipment_inr}` : "—"}
          sub={`Threshold: ₹${data.cost_threshold_inr} · Est. RTO saved: ₹${data.estimated_rto_savings_min_inr}–₹${data.estimated_rto_savings_max_inr}`}
          accent={overCostThreshold ? "amber" : "emerald"}
        />
      </div>

      {/* Unit Economics & Cost Breakdown */}
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
        <div className="bg-white dark:bg-[#0a0a0a] border border-slate-200 dark:border-neutral-800 rounded-md p-4 space-y-3">
          <div className="flex items-center justify-between">
            <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-600 dark:text-neutral-400">
              Cost Breakdown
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
            <div className="py-2 flex justify-between">
              <dt className="text-slate-500 dark:text-neutral-400">Actual LLM Token Cost</dt>
              <dd className="font-mono text-slate-900 dark:text-white">₹{data.actual_llm_cost_inr.toFixed(4)}</dd>
            </div>
            <div className="py-2 flex justify-between">
              <dt className="text-slate-500 dark:text-neutral-400">Projected WhatsApp Session Cost</dt>
              <dd className="font-mono text-slate-900 dark:text-white">₹{data.projected_wa_cost_inr.toFixed(2)}</dd>
            </div>
            <div className="py-2 flex justify-between">
              <dt className="text-slate-500 dark:text-neutral-400">Infrastructure Cost</dt>
              <dd className="font-mono text-slate-900 dark:text-white">₹{data.infra_cost_inr.toFixed(4)}</dd>
            </div>
            <div className="py-2 flex justify-between font-semibold">
              <dt className="text-slate-800 dark:text-neutral-200">Total Operating Cost</dt>
              <dd className="font-mono text-slate-900 dark:text-white">₹{data.total_cost_inr.toFixed(2)}</dd>
            </div>
          </dl>
        </div>

        {/* Brand Breakdown */}
        <div className="bg-white dark:bg-[#0a0a0a] border border-slate-200 dark:border-neutral-800 rounded-md p-4">
          <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-600 dark:text-neutral-400 mb-3">
            Brand Performance
          </h3>
          {data.brand_breakdown.length === 0 ? (
            <div className="text-xs text-slate-500 dark:text-neutral-400 py-6 text-center">No NDR records ingested yet.</div>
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
                    <th className="py-1.5 font-medium text-right">30m SLA</th>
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
                      <td className="py-2 text-right font-mono">{b.sla_30m_pct}%</td>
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
      <div className="mt-1 text-[11px] text-slate-500 dark:text-neutral-400 truncate">{sub}</div>
    </div>
  );
};
