import React from "react";

const STATUS_STYLES: Record<string, string> = {
  escalated: "bg-rose-50 text-rose-700 border-rose-200 dark:bg-rose-950 dark:text-rose-300 dark:border-rose-700",
  pending_reconciliation: "bg-amber-50 text-amber-800 border-amber-200 dark:bg-amber-950 dark:text-amber-300 dark:border-amber-700",
  executing_write: "bg-amber-50 text-amber-800 border-amber-200 dark:bg-amber-950 dark:text-amber-300 dark:border-amber-700",
  resolved_rescued: "bg-emerald-50 text-emerald-700 border-emerald-200 dark:bg-emerald-950 dark:text-emerald-300 dark:border-emerald-700",
  confirmed: "bg-emerald-50 text-emerald-700 border-emerald-200 dark:bg-emerald-950 dark:text-emerald-300 dark:border-emerald-700",
  reconciled_confirmed: "bg-emerald-50 text-emerald-700 border-emerald-200 dark:bg-emerald-950 dark:text-emerald-300 dark:border-emerald-700",
  resolved_rto: "bg-slate-100 text-slate-700 border-slate-300 dark:bg-neutral-900 dark:text-neutral-200 dark:border-neutral-700",
  opted_out: "bg-rose-100 text-rose-800 border-rose-300 dark:bg-rose-950 dark:text-rose-200 dark:border-rose-700",
  awaiting_confirmation: "bg-sky-50 text-sky-700 border-sky-200 dark:bg-neutral-900 dark:text-amber-200 dark:border-neutral-600",
  awaiting_reply: "bg-slate-100 text-slate-700 border-slate-200 dark:bg-neutral-900 dark:text-neutral-300 dark:border-neutral-700",
  reminder_sent: "bg-indigo-50 text-indigo-700 border-indigo-200 dark:bg-neutral-900 dark:text-neutral-200 dark:border-neutral-600",
  human_active: "bg-indigo-50 text-indigo-700 border-indigo-200 dark:bg-white/10 dark:text-white dark:border-neutral-500",
  ai_active: "bg-teal-50 text-teal-700 border-teal-200 dark:bg-emerald-950 dark:text-emerald-300 dark:border-emerald-700",
  locked: "bg-slate-100 text-slate-600 border-slate-200 dark:bg-neutral-900 dark:text-neutral-400 dark:border-neutral-700",
  failed: "bg-rose-50 text-rose-700 border-rose-200 dark:bg-rose-950 dark:text-rose-300 dark:border-rose-700",
  uncertain: "bg-amber-50 text-amber-800 border-amber-200 dark:bg-amber-950 dark:text-amber-300 dark:border-amber-700",
};

export const StatusBadge: React.FC<{ value: string; label?: string }> = ({ value, label }) => {
  const cls =
    STATUS_STYLES[value] ||
    "bg-slate-100 text-slate-700 border-slate-200 dark:bg-neutral-900 dark:text-neutral-200 dark:border-neutral-700";
  return (
    <span
      className={`inline-flex items-center px-2 py-0.5 rounded border text-[11px] font-medium whitespace-nowrap ${cls}`}
    >
      {label ?? value.replace(/_/g, " ")}
    </span>
  );
};
