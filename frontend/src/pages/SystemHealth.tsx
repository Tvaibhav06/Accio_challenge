import React, { useCallback, useEffect, useState } from "react";
import { Download, RefreshCw, Webhook } from "lucide-react";
import { StatusBadge } from "../components/badges/StatusBadge";
import { adminApi, ApiError } from "../services/api";
import type { AdminHealthResponse, AuthUser } from "../types";

export const SystemHealth: React.FC<{ user: AuthUser }> = ({ user }) => {
  const [health, setHealth] = useState<AdminHealthResponse | null>(null);
  const [webhookUrl, setWebhookUrl] = useState("");
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setError(null);
    try {
      const h = await adminApi.health();
      setHealth(h);
      if (h.webhook.url) setWebhookUrl(h.webhook.url);
    } catch (err) {
      setError(err instanceof ApiError ? err.detail : "Failed to load admin health");
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const handlePollNow = async () => {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const res = await adminApi.pollNow();
      setNotice(`Poll complete: fetched ${res.fetched} NDRs (${res.new_ndrs} new).`);
      await load();
    } catch (err) {
      setError(err instanceof ApiError ? err.detail : "Poll failed");
    } finally {
      setBusy(false);
    }
  };

  const handleRegisterWebhook = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const res = await adminApi.registerWebhook(webhookUrl);
      setNotice(`Webhook registered: ${res.webhook_url}`);
      await load();
    } catch (err) {
      setError(err instanceof ApiError ? err.detail : "Webhook registration failed");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="p-4 lg:p-6 max-w-6xl w-full mx-auto space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="text-base font-semibold text-slate-900 dark:text-white">System Health & Audit</h2>
          <p className="text-xs text-slate-500 dark:text-neutral-400">
            Live TMS connectivity, circuit breaker, shared PostgreSQL rate limit, poller lag, worker heartbeat, and queue telemetry.
            {health?.checked_at && ` Checked ${new Date(health.checked_at).toLocaleTimeString()}`}
          </p>
        </div>
        <div className="flex items-center gap-2">
          <button
            type="button"
            disabled={busy}
            onClick={() => void load()}
            className="inline-flex items-center gap-1.5 rounded border border-slate-200 dark:border-neutral-700 bg-white dark:bg-[#0a0a0a] px-3 py-1.5 text-xs font-medium text-slate-700 dark:text-white hover:bg-slate-50 dark:hover:bg-neutral-900"
          >
            <RefreshCw className="w-3.5 h-3.5" />
            Refresh
          </button>
          <a
            href="/api/admin/audit-export?format=csv"
            className="inline-flex items-center gap-1.5 rounded border border-slate-200 dark:border-neutral-700 bg-white dark:bg-[#0a0a0a] px-3 py-1.5 text-xs font-medium text-slate-700 dark:text-white hover:bg-slate-50 dark:hover:bg-neutral-900"
          >
            <Download className="w-3.5 h-3.5" />
            Export Audit CSV
          </a>
          {user.role === "admin" && (
            <button
              type="button"
              disabled={busy}
              onClick={handlePollNow}
              className="inline-flex items-center gap-1.5 rounded bg-slate-900 dark:bg-white px-3 py-1.5 text-xs font-medium text-white dark:text-black hover:bg-slate-800 dark:hover:bg-neutral-200 disabled:opacity-50"
            >
              <RefreshCw className="w-3.5 h-3.5" />
              Poll TMS Now
            </button>
          )}
        </div>
      </div>

      {notice && (
        <div className="rounded border border-emerald-200 dark:border-emerald-700 bg-emerald-50 dark:bg-emerald-950 px-3 py-2 text-xs text-emerald-800 dark:text-emerald-200">
          {notice}
        </div>
      )}
      {error && (
        <div className="rounded border border-rose-200 dark:border-rose-700 bg-rose-50 dark:bg-rose-950 px-3 py-2 text-xs text-rose-800 dark:text-rose-200">
          {error}
        </div>
      )}

      {health && (
        <>
          <div className="grid grid-cols-2 lg:grid-cols-4 gap-3">
            <div className="bg-white dark:bg-[#0a0a0a] border border-slate-200 dark:border-neutral-800 rounded-md p-3.5">
              <div className="text-[11px] text-slate-500 dark:text-neutral-400 uppercase">PostgreSQL</div>
              <div className="mt-1 text-sm font-semibold text-emerald-700 dark:text-emerald-400">{health.database}</div>
              <div className="mt-0.5 text-[11px] text-slate-500 dark:text-neutral-400 truncate">Tenant: {health.tenant_name}</div>
            </div>

            <div className="bg-white dark:bg-[#0a0a0a] border border-slate-200 dark:border-neutral-800 rounded-md p-3.5">
              <div className="text-[11px] text-slate-500 dark:text-neutral-400 uppercase">TMS & Circuit Breaker</div>
              <div className={`mt-1 text-sm font-semibold ${health.tms_reachable ? "text-emerald-700 dark:text-emerald-400" : "text-rose-700 dark:text-rose-400"}`}>
                {health.tms_reachable ? "Reachable" : `Unreachable (${health.tms_error || "error"})`}
              </div>
              <div className="mt-0.5 text-[11px] text-slate-500 dark:text-neutral-400">
                Circuit: {health.circuit_breaker?.state ?? "closed"} ({health.circuit_breaker?.consecutive_failures ?? 0} errs) · Key: {health.has_active_tms_key ? "Active" : "Missing"}
              </div>
            </div>

            <div className="bg-white dark:bg-[#0a0a0a] border border-slate-200 dark:border-neutral-800 rounded-md p-3.5">
              <div className="text-[11px] text-slate-500 dark:text-neutral-400 uppercase">Shared Rate Limit</div>
              <div className="mt-1 text-sm font-semibold font-mono text-slate-900 dark:text-white">
                {health.rate_limit.high_used + health.rate_limit.low_used} / {health.rate_limit.ceiling_rpm} RPM
              </div>
              <div className="mt-0.5 text-[11px] text-slate-500 dark:text-neutral-400">
                High: {health.rate_limit.high_used} · Low: {health.rate_limit.low_used} · {health.rate_limit.cooldown_active ? "429 Cooldown Active" : "Ready"}
              </div>
            </div>

            <div className="bg-white dark:bg-[#0a0a0a] border border-slate-200 dark:border-neutral-800 rounded-md p-3.5">
              <div className="text-[11px] text-slate-500 dark:text-neutral-400 uppercase">Worker & Poller</div>
              <div className={`mt-1 text-sm font-semibold ${health.worker?.alive ? "text-emerald-700 dark:text-emerald-400" : "text-amber-700 dark:text-amber-400"}`}>
                {health.worker?.alive ? "Worker Active" : "Worker Not Detected"}
              </div>
              <div className="mt-0.5 text-[11px] text-slate-500 dark:text-neutral-400">
                {health.poller?.last_poll_at
                  ? `Poll lag: ${health.poller.poll_lag_seconds ?? 0}s`
                  : "No poll recorded yet"}
              </div>
            </div>

            <div className="bg-white dark:bg-[#0a0a0a] border border-slate-200 dark:border-neutral-800 rounded-md p-3.5">
              <div className="text-[11px] text-slate-500 dark:text-neutral-400 uppercase">Outbox & Reconciliation</div>
              <div className="mt-1 text-sm font-semibold font-mono text-slate-900 dark:text-white">
                {health.queue.pending_reconciliations} reconciling
              </div>
              <div className="mt-0.5 text-[11px] text-slate-500 dark:text-neutral-400">
                {health.queue.pending_tms_writes ?? 0} active writes · Full sweep:{" "}
                {health.poller?.last_full_reconcile_at ? new Date(health.poller.last_full_reconcile_at).toLocaleTimeString() : "Pending"}
              </div>
            </div>

            <div className="bg-white dark:bg-[#0a0a0a] border border-slate-200 dark:border-neutral-800 rounded-md p-3.5">
              <div className="text-[11px] text-slate-500 dark:text-neutral-400 uppercase">Job Queue</div>
              <div className="mt-1 text-sm font-semibold font-mono text-slate-900 dark:text-white">
                {health.queue.pending_jobs} pending · {health.queue.leased_jobs ?? 0} leased
              </div>
              <div className={`mt-0.5 text-[11px] ${(health.queue.failed_jobs ?? 0) > 0 ? "text-rose-700 dark:text-rose-400" : "text-slate-500 dark:text-neutral-400"}`}>
                {health.queue.failed_jobs ?? 0} failed jobs
              </div>
            </div>

            <div className="bg-white dark:bg-[#0a0a0a] border border-slate-200 dark:border-neutral-800 rounded-md p-3.5">
              <div className="text-[11px] text-slate-500 dark:text-neutral-400 uppercase">Webhook Status</div>
              <div className={`mt-1 text-sm font-semibold ${health.webhook.registered ? "text-emerald-700 dark:text-emerald-400" : "text-amber-700 dark:text-amber-400"}`}>
                {health.webhook.registered ? "Registered" : "Not Registered"}
              </div>
              <div className="mt-0.5 text-[11px] text-slate-500 dark:text-neutral-400 truncate">
                {health.webhook.url || "Poller active fallback"}
              </div>
            </div>

            <div className="bg-white dark:bg-[#0a0a0a] border border-slate-200 dark:border-neutral-800 rounded-md p-3.5">
              <div className="text-[11px] text-slate-500 dark:text-neutral-400 uppercase">LLM Provider</div>
              <div className={`mt-1 text-sm font-semibold ${
                health.llm?.status === "missing_api_key"
                  ? "text-rose-700 dark:text-rose-400"
                  : health.llm?.status === "configured"
                  ? "text-emerald-700 dark:text-emerald-400"
                  : "text-amber-700 dark:text-amber-300"
              }`}>
                {health.llm?.provider || "local"} ({health.llm?.status || "local_deterministic"})
              </div>
              <div className="mt-0.5 text-[11px] text-slate-500 dark:text-neutral-400 truncate">
                Model: {health.llm?.model || "deterministic-v1"}
              </div>
            </div>
          </div>

          {user.role === "admin" && (
            <form
              onSubmit={handleRegisterWebhook}
              className="bg-white dark:bg-[#0a0a0a] border border-slate-200 dark:border-neutral-800 rounded-md p-4 flex flex-col sm:flex-row sm:items-end gap-3"
            >
              <div className="flex-1">
                <label htmlFor="wh-url" className="block text-xs font-medium text-slate-700 dark:text-neutral-200 mb-1">
                  Webhook Endpoint URL (POST /v1/webhooks)
                </label>
                <input
                  id="wh-url"
                  type="url"
                  required
                  value={webhookUrl}
                  onChange={(e) => setWebhookUrl(e.target.value)}
                  placeholder="https://your-domain.example/api/webhooks/tms"
                  className="w-full rounded border border-slate-300 dark:border-neutral-700 bg-white dark:bg-black px-3 py-1.5 text-xs text-slate-900 dark:text-white"
                />
              </div>
              <button
                type="submit"
                disabled={busy}
                className="inline-flex items-center justify-center gap-1.5 rounded border border-slate-300 dark:border-neutral-700 bg-white dark:bg-neutral-900 px-3 py-1.5 text-xs font-medium text-slate-800 dark:text-white hover:bg-slate-50 dark:hover:bg-neutral-800"
              >
                <Webhook className="w-3.5 h-3.5" />
                Register Webhook
              </button>
            </form>
          )}

          <div className="bg-white dark:bg-[#0a0a0a] border border-slate-200 dark:border-neutral-800 rounded-md p-4">
            <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-600 dark:text-neutral-400 mb-3">
              Recent Sanitized Write Errors
            </h3>
            {health.recent_errors.length === 0 ? (
              <div className="text-xs text-slate-500 dark:text-neutral-400 py-4">No recent TMS write errors recorded.</div>
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full text-xs text-left">
                  <thead className="border-b border-slate-200 dark:border-neutral-800 text-slate-500 dark:text-neutral-400">
                    <tr>
                      <th className="py-1.5">Action</th>
                      <th className="py-1.5">Status</th>
                      <th className="py-1.5">HTTP</th>
                      <th className="py-1.5">Error Summary</th>
                      <th className="py-1.5">Updated</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100 dark:divide-neutral-800">
                    {health.recent_errors.map((err) => (
                      <tr key={err.id}>
                        <td className="py-2 font-medium">{err.action_type}</td>
                        <td className="py-2"><StatusBadge value={err.status} /></td>
                        <td className="py-2 font-mono">{err.http_status ?? "—"}</td>
                        <td className="py-2 text-slate-600 dark:text-neutral-300">{err.error}</td>
                        <td className="py-2 text-slate-500 dark:text-neutral-400 font-mono">{new Date(err.updated_at).toLocaleString()}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        </>
      )}
    </div>
  );
};
