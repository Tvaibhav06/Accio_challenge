import React, { useCallback, useEffect, useState } from "react";
import {
  AlertTriangle,
  ArrowLeft,
  Ban,
  Check,
  ExternalLink,
  Eye,
  Hand,
  Play,
  RefreshCw,
  Search,
  Send,
} from "lucide-react";
import { StatusBadge } from "../components/badges/StatusBadge";
import { ManualActionKind, ManualActionModal } from "../features/actions/ManualActionModal";
import { ApiError, opsApi } from "../services/api";
import type { AuthUser, QueueBucket, QueueItem, ShipmentDetailResponse } from "../types";

interface OperationsProps {
  user: AuthUser;
  refreshSignal: number;
  onOpenSimulator: (awb: string) => void;
}

const BUCKETS: Array<{ id: QueueBucket; label: string }> = [
  { id: "escalated", label: "Escalated / Needs Attention" },
  { id: "ai_active", label: "AI Active" },
  { id: "human_active", label: "Human Active" },
  { id: "pending_reconciliation", label: "Pending Reconciliation" },
  { id: "rescued", label: "Rescued" },
  { id: "rto_opted_out", label: "RTO / Opted-Out" },
  { id: "all", label: "All" },
];

export const Operations: React.FC<OperationsProps> = ({
  user,
  refreshSignal,
  onOpenSimulator,
}) => {
  const [bucket, setBucket] = useState<QueueBucket>("all");
  const [awbSearch, setAwbSearch] = useState("");
  const [reasonFilter, setReasonFilter] = useState("");
  const [langFilter, setLangFilter] = useState("");
  const [brandFilter, setBrandFilter] = useState("");
  const [dateFrom, setDateFrom] = useState("");
  const [dateTo, setDateTo] = useState("");
  const [page, setPage] = useState(1);

  const [queueItems, setQueueItems] = useState<QueueItem[]>([]);
  const [total, setTotal] = useState(0);
  const [bucketCounts, setBucketCounts] = useState<Record<string, number>>({});
  const [loadingQueue, setLoadingQueue] = useState(true);

  const [selectedAwb, setSelectedAwb] = useState<string | null>(null);
  const [detail, setDetail] = useState<ShipmentDetailResponse | null>(null);
  const [loadingDetail, setLoadingDetail] = useState(false);

  const [revealedPhone, setRevealedPhone] = useState<string | null>(null);
  const [operatorDraft, setOperatorDraft] = useState("");
  const [opError, setOpError] = useState<string | null>(null);
  const [opBusy, setOpBusy] = useState(false);

  // Resume modal state
  const [showResumeModal, setShowResumeModal] = useState(false);
  const [resumeSummary, setResumeSummary] = useState("");
  const [resumeError, setResumeError] = useState<string | null>(null);

  // Manual TMS action modal
  const [activeManualAction, setActiveManualAction] = useState<ManualActionKind | null>(null);

  const canOperate = user.role === "ndr_agent" || user.role === "ops_head";

  const fetchQueue = useCallback(async () => {
    setLoadingQueue(true);
    try {
      const res = await opsApi.listShipments({
        queue_bucket: bucket,
        awb: awbSearch,
        reason_code: reasonFilter,
        language: langFilter,
        brand: brandFilter,
        date_from: dateFrom,
        date_to: dateTo,
        page,
        per_page: 25,
      });
      setQueueItems(res.items);
      setTotal(res.total);
      setBucketCounts(res.bucket_counts);
      setSelectedAwb((prev) => {
        if (prev && res.items.some((i) => i.awb === prev)) return prev;
        return res.items[0]?.awb ?? prev;
      });
    } catch (err) {
      setOpError(err instanceof ApiError ? err.detail : "Failed to load queue");
    } finally {
      setLoadingQueue(false);
    }
  }, [bucket, awbSearch, reasonFilter, langFilter, brandFilter, dateFrom, dateTo, page]);

  const fetchDetail = useCallback(async (awb: string | null) => {
    if (!awb) {
      setDetail(null);
      return;
    }
    setLoadingDetail(true);
    try {
      const d = await opsApi.getShipment(awb);
      setDetail(d);
    } catch (err) {
      setOpError(err instanceof ApiError ? err.detail : "Failed to load shipment details");
    } finally {
      setLoadingDetail(false);
    }
  }, []);

  useEffect(() => {
    void fetchQueue();
  }, [fetchQueue, refreshSignal]);

  useEffect(() => {
    setRevealedPhone(null);
    setOpError(null);
    void fetchDetail(selectedAwb);
  }, [selectedAwb, fetchDetail, refreshSignal]);

  const handleRevealPhone = async () => {
    if (!detail) return;
    setOpBusy(true);
    setOpError(null);
    try {
      const res = await opsApi.revealPhone(detail.shipment.awb);
      setRevealedPhone(res.phone);
      await fetchDetail(detail.shipment.awb);
    } catch (err) {
      setOpError(err instanceof ApiError ? err.detail : "Failed to reveal phone");
    } finally {
      setOpBusy(false);
    }
  };

  const handleTakeover = async () => {
    if (!detail?.conversation) return;
    setOpBusy(true);
    setOpError(null);
    try {
      await opsApi.takeover(detail.conversation.id);
      await Promise.all([fetchQueue(), fetchDetail(detail.shipment.awb)]);
    } catch (err) {
      setOpError(err instanceof ApiError ? err.detail : "Takeover failed");
    } finally {
      setOpBusy(false);
    }
  };

  const handleResumeSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!detail?.conversation) return;
    setOpBusy(true);
    setResumeError(null);
    try {
      await opsApi.resume(detail.conversation.id, resumeSummary);
      setShowResumeModal(false);
      setResumeSummary("");
      await Promise.all([fetchQueue(), fetchDetail(detail.shipment.awb)]);
    } catch (err) {
      setResumeError(err instanceof ApiError ? err.detail : "Unable to resume AI");
    } finally {
      setOpBusy(false);
    }
  };

  const handleOperatorReply = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!detail?.conversation || !operatorDraft.trim()) return;
    setOpBusy(true);
    setOpError(null);
    try {
      await opsApi.sendOperatorMessage(detail.conversation.id, operatorDraft.trim());
      setOperatorDraft("");
      await fetchDetail(detail.shipment.awb);
    } catch (err) {
      setOpError(err instanceof ApiError ? err.detail : "Failed to send operator reply");
    } finally {
      setOpBusy(false);
    }
  };

  const conv = detail?.conversation;
  const sh = detail?.shipment;
  const isOptedOut = Boolean(sh?.opted_out || conv?.status === "opted_out");
  const isHumanActive = conv?.control_mode === "human_active";
  const hasInflightWrite = Boolean(conv?.has_inflight_write);
  const hasTerminalWrite = Boolean(conv?.has_terminal_confirmed_write);

  return (
    <div className="flex-1 flex flex-col min-h-0">
      {/* Queue Category Tabs */}
      <div className="bg-white dark:bg-[#0a0a0a] border-b border-slate-200 dark:border-neutral-800 px-4 lg:px-6 py-2 flex items-center gap-1.5 overflow-x-auto">
        {BUCKETS.map((b) => {
          const active = bucket === b.id;
          const cnt = bucketCounts[b.id] ?? 0;
          return (
            <button
              key={b.id}
              type="button"
              onClick={() => {
                setBucket(b.id);
                setPage(1);
              }}
              className={`inline-flex shrink-0 items-center gap-1.5 px-2.5 py-1 rounded text-xs font-medium border transition-colors ${
                active
                  ? "bg-slate-900 text-white border-slate-900 dark:bg-white dark:text-black dark:border-white"
                  : "bg-white dark:bg-black text-slate-600 dark:text-neutral-300 border-slate-200 dark:border-neutral-800 hover:bg-slate-50 dark:hover:bg-neutral-900"
              }`}
            >
              <span>{b.label}</span>
              <span
                className={`font-mono text-[10px] px-1.5 py-0.2 rounded ${
                  active ? "bg-slate-700 text-slate-100 dark:bg-neutral-800 dark:text-white" : "bg-slate-100 dark:bg-neutral-900 text-slate-700 dark:text-neutral-300"
                }`}
              >
                {cnt}
              </span>
            </button>
          );
        })}
      </div>

      {/* Filter Toolbar */}
      <div className="bg-white dark:bg-[#0a0a0a] border-b border-slate-200 dark:border-neutral-800 px-4 lg:px-6 py-2.5 flex flex-wrap items-center gap-2">
        <div className="relative flex-1 min-w-[180px] max-w-xs">
          <Search className="w-3.5 h-3.5 text-slate-400 dark:text-neutral-500 absolute left-2.5 top-2.5" />
          <input
            type="text"
            value={awbSearch}
            onChange={(e) => {
              setAwbSearch(e.target.value);
              setPage(1);
            }}
            placeholder="Search by AWB..."
            aria-label="Search by AWB"
            className="w-full rounded border border-slate-300 dark:border-neutral-700 bg-white dark:bg-black pl-8 pr-2.5 py-1.5 text-xs text-slate-900 dark:text-white focus:outline-none focus:ring-1 focus:ring-slate-900 dark:focus:ring-white"
          />
        </div>

        <input
          type="text"
          value={brandFilter}
          onChange={(e) => {
            setBrandFilter(e.target.value);
            setPage(1);
          }}
          placeholder="Brand..."
          aria-label="Filter by brand"
          className="w-28 rounded border border-slate-300 dark:border-neutral-700 bg-white dark:bg-black px-2.5 py-1.5 text-xs text-slate-900 dark:text-white"
        />

        <select
          aria-label="Filter by NDR reason"
          value={reasonFilter}
          onChange={(e) => {
            setReasonFilter(e.target.value);
            setPage(1);
          }}
          className="rounded border border-slate-300 dark:border-neutral-700 px-2.5 py-1.5 text-xs bg-white dark:bg-black text-slate-900 dark:text-white"
        >
          <option value="">All Reasons</option>
          <option value="CUSTOMER_NOT_REACHABLE">Customer Not Reachable</option>
          <option value="ADDRESS_ISSUE">Address Issue</option>
          <option value="FUTURE_DELIVERY_REQUESTED">Future Delivery</option>
          <option value="COD_NOT_READY">COD Not Ready</option>
          <option value="CUSTOMER_REFUSED">Customer Refused</option>
        </select>

        <select
          aria-label="Filter by language"
          value={langFilter}
          onChange={(e) => {
            setLangFilter(e.target.value);
            setPage(1);
          }}
          className="rounded border border-slate-300 dark:border-neutral-700 px-2.5 py-1.5 text-xs bg-white dark:bg-black text-slate-900 dark:text-white"
        >
          <option value="">All Languages</option>
          <option value="en">English</option>
          <option value="hinglish">Hinglish (Roman)</option>
          <option value="hi">Hindi (Devanagari)</option>
          <option value="ta">Tamil</option>
        </select>

        <input
          type="date"
          aria-label="Date from"
          value={dateFrom}
          onChange={(e) => setDateFrom(e.target.value)}
          className="rounded border border-slate-300 dark:border-neutral-700 bg-white dark:bg-black px-2 py-1.5 text-xs text-slate-900 dark:text-white"
        />
        <input
          type="date"
          aria-label="Date to"
          value={dateTo}
          onChange={(e) => setDateTo(e.target.value)}
          className="rounded border border-slate-300 dark:border-neutral-700 bg-white dark:bg-black px-2 py-1.5 text-xs text-slate-900 dark:text-white"
        />

        <button
          type="button"
          onClick={() => void fetchQueue()}
          className="inline-flex items-center gap-1 rounded border border-slate-200 dark:border-neutral-700 bg-white dark:bg-black px-2.5 py-1.5 text-xs text-slate-600 dark:text-white hover:bg-slate-50 dark:hover:bg-neutral-900"
        >
          <RefreshCw className="w-3.5 h-3.5" />
          Refresh
        </button>
      </div>

      {/* Split-Pane Workbench */}
      <div className="flex-1 grid grid-cols-1 lg:grid-cols-12 min-h-0">
        {/* Left Queue Pane */}
        <section
          aria-label="Shipment Queue"
          className={`lg:col-span-5 xl:col-span-4 border-r border-slate-200 dark:border-neutral-800 bg-white dark:bg-[#0a0a0a] overflow-y-auto ${
            selectedAwb ? "hidden lg:block" : "block"
          }`}
        >
          <div className="px-4 py-2 border-b border-slate-100 dark:border-neutral-800 flex items-center justify-between text-[11px] text-slate-500 dark:text-neutral-400">
            <span>{total} shipments matching filters</span>
            <span>Page {page}</span>
          </div>

          {loadingQueue && queueItems.length === 0 ? (
            <div className="p-6 text-xs text-slate-500 dark:text-neutral-400">Loading NDR queue...</div>
          ) : queueItems.length === 0 ? (
            <div className="p-8 text-center text-xs text-slate-500 dark:text-neutral-400">
              No shipments found in this queue view.
            </div>
          ) : (
            <ul className="divide-y divide-slate-100 dark:divide-neutral-800">
              {queueItems.map((item) => {
                const selected = item.awb === selectedAwb;
                return (
                  <li key={item.awb}>
                    <button
                      type="button"
                      onClick={() => setSelectedAwb(item.awb)}
                      className={`w-full text-left px-4 py-3 transition-colors hover:bg-slate-50 dark:hover:bg-neutral-900 ${
                        selected ? "bg-slate-100/90 dark:bg-[#141414] border-l-2 border-l-slate-900 dark:border-l-white" : ""
                      }`}
                    >
                      <div className="flex items-center justify-between gap-2">
                        <span className="font-mono text-xs font-semibold text-slate-900 dark:text-white">
                          {item.awb}
                        </span>
                        <div className="flex items-center gap-1">
                          <StatusBadge value={item.conversation_status} />
                          <StatusBadge value={item.control_mode} />
                        </div>
                      </div>

                      <div className="mt-1 flex items-center justify-between text-xs text-slate-700 dark:text-neutral-200">
                        <span className="font-medium truncate">
                          {item.brand} · {item.customer_first_name}
                        </span>
                        <span className="font-mono text-[11px] text-slate-500 dark:text-neutral-400">
                          {item.phone_masked}
                        </span>
                      </div>

                      <div className="mt-1.5 flex flex-wrap items-center justify-between gap-1 text-[11px] text-slate-500 dark:text-neutral-400">
                        <span>{item.reason_code.replace(/_/g, " ")}</span>
                        <div className="flex items-center gap-2">
                          <span className="uppercase font-mono">{item.language}</span>
                          {item.assigned_operator && (
                            <span className="text-indigo-700 dark:text-white font-semibold">
                              @{item.assigned_operator.split(" ")[0]}
                            </span>
                          )}
                          {item.has_inflight_write && (
                            <span className="text-amber-700 dark:text-amber-400 font-medium">Write In Flight</span>
                          )}
                        </div>
                      </div>
                    </button>
                  </li>
                );
              })}
            </ul>
          )}

          {total > 25 && (
            <div className="p-3 border-t border-slate-100 dark:border-neutral-800 flex justify-between text-xs">
              <button
                type="button"
                disabled={page <= 1}
                onClick={() => setPage((p) => Math.max(1, p - 1))}
                className="px-2.5 py-1 rounded border border-slate-200 dark:border-neutral-700 dark:text-white disabled:opacity-40"
              >
                Previous
              </button>
              <button
                type="button"
                disabled={page * 25 >= total}
                onClick={() => setPage((p) => p + 1)}
                className="px-2.5 py-1 rounded border border-slate-200 dark:border-neutral-700 dark:text-white disabled:opacity-40"
              >
                Next
              </button>
            </div>
          )}
        </section>

        {/* Right Case Detail Workbench */}
        <section
          aria-label="Shipment Workbench"
          className={`lg:col-span-7 xl:col-span-8 bg-slate-50 dark:bg-black overflow-y-auto p-4 lg:p-5 space-y-4 ${
            selectedAwb ? "block" : "hidden lg:block"
          }`}
        >
          {!selectedAwb ? (
            <div className="h-full flex items-center justify-center text-xs text-slate-500 dark:text-neutral-400">
              Select an NDR case from the queue to inspect conversation, policy state, and timeline.
            </div>
          ) : loadingDetail && !detail ? (
            <div className="text-xs text-slate-500 dark:text-neutral-400">Loading shipment workbench...</div>
          ) : detail && sh ? (
            <>
              <button
                type="button"
                onClick={() => setSelectedAwb(null)}
                className="lg:hidden inline-flex items-center gap-1 text-xs font-medium text-slate-700 dark:text-white mb-1"
              >
                <ArrowLeft className="w-3.5 h-3.5" /> Back to Queue
              </button>

              {opError && (
                <div role="alert" className="rounded border border-rose-200 dark:border-rose-700 bg-rose-50 dark:bg-rose-950 px-3 py-2 text-xs text-rose-800 dark:text-rose-200">
                  {opError}
                </div>
              )}

              {isOptedOut && (
                <div className="rounded border border-rose-300 dark:border-rose-700 bg-rose-50 dark:bg-rose-950 px-3 py-2 text-xs text-rose-900 dark:text-rose-200 flex items-center gap-2">
                  <Ban className="w-4 h-4 shrink-0" />
                  <span>
                    Customer opted out (<strong>STOP</strong>). All automated and manual outbound messaging is permanently blocked.
                  </span>
                </div>
              )}

              {hasInflightWrite && (
                <div className="rounded border border-amber-300 dark:border-amber-700 bg-amber-50 dark:bg-amber-950 px-3 py-2 text-xs text-amber-900 dark:text-amber-200 flex items-center gap-2">
                  <AlertTriangle className="w-4 h-4 shrink-0" />
                  <span>
                    An active TMS write claim is in flight. Conflicting manual actions and AI resumption are locked until reconciliation finishes.
                  </span>
                </div>
              )}

              {/* Header Card */}
              <div className="bg-white dark:bg-[#0a0a0a] border border-slate-200 dark:border-neutral-800 rounded-md p-4">
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div>
                    <div className="flex items-center gap-2">
                      <h2 className="font-mono text-sm font-semibold text-slate-900 dark:text-white">{sh.awb}</h2>
                      <span className="text-xs text-slate-500 dark:text-neutral-400">· {sh.brand}</span>
                      {conv && <StatusBadge value={conv.status} />}
                      {conv && <StatusBadge value={conv.control_mode} />}
                    </div>
                    <p className="mt-1 text-xs text-slate-600 dark:text-neutral-300">
                      {detail.ndr?.reason_code} — {detail.ndr?.courier_remark || "No remark"} · Attempt #{detail.ndr?.attempt_no ?? 1} · ₹{sh.cod_amount} ({sh.payment_mode})
                    </p>
                  </div>

                  <div className="flex flex-wrap items-center gap-2">
                    <button
                      type="button"
                      onClick={() => onOpenSimulator(sh.awb)}
                      className="inline-flex items-center gap-1.5 rounded border border-slate-300 dark:border-neutral-700 bg-white dark:bg-black px-2.5 py-1.5 text-xs font-medium text-slate-800 dark:text-white hover:bg-slate-50 dark:hover:bg-neutral-900"
                    >
                      <ExternalLink className="w-3.5 h-3.5" />
                      Open Customer Chat
                    </button>

                    {canOperate && conv && !isOptedOut && !isHumanActive && (
                      <button
                        type="button"
                        disabled={opBusy}
                        onClick={handleTakeover}
                        className="inline-flex items-center gap-1.5 rounded bg-slate-900 dark:bg-white px-3 py-1.5 text-xs font-medium text-white dark:text-black hover:bg-slate-800 dark:hover:bg-neutral-200 disabled:opacity-50"
                      >
                        <Hand className="w-3.5 h-3.5" />
                        Take Over
                      </button>
                    )}

                    {canOperate && conv && !isOptedOut && isHumanActive && (
                      <button
                        type="button"
                        disabled={opBusy}
                        onClick={() => {
                          setResumeError(null);
                          setShowResumeModal(true);
                        }}
                        className="inline-flex items-center gap-1.5 rounded border border-slate-300 dark:border-neutral-700 bg-white dark:bg-neutral-900 px-3 py-1.5 text-xs font-medium text-slate-800 dark:text-white hover:bg-slate-50 dark:hover:bg-neutral-800"
                      >
                        <Play className="w-3.5 h-3.5" />
                        Resume AI
                      </button>
                    )}
                  </div>
                </div>

                <div className="mt-3 pt-3 border-t border-slate-100 dark:border-neutral-800 grid grid-cols-1 sm:grid-cols-3 gap-2 text-xs">
                  <div>
                    <span className="text-slate-500 dark:text-neutral-400">Customer:</span>{" "}
                    <span className="font-medium text-slate-900 dark:text-white">{sh.customer_first_name}</span>{" "}
                    <span className="font-mono text-slate-600 dark:text-neutral-300">
                      ({revealedPhone || sh.phone_masked})
                    </span>
                    {canOperate && !revealedPhone && (
                      <button
                        type="button"
                        disabled={opBusy}
                        onClick={handleRevealPhone}
                        className="ml-2 inline-flex items-center gap-1 text-[11px] font-medium text-indigo-700 dark:text-white underline decoration-neutral-500 hover:decoration-white"
                      >
                        <Eye className="w-3 h-3" /> Reveal Phone
                      </button>
                    )}
                  </div>
                  <div>
                    <span className="text-slate-500 dark:text-neutral-400">TMS Status:</span>{" "}
                    <span className="font-mono font-medium text-slate-900 dark:text-white">{sh.tms_status}</span>
                    {sh.next_attempt?.date && (
                      <span className="text-slate-600 dark:text-neutral-300"> ({sh.next_attempt.date} {sh.next_attempt.slot})</span>
                    )}
                  </div>
                  <div>
                    <span className="text-slate-500 dark:text-neutral-400">Outcome:</span>{" "}
                    <span className="font-medium text-slate-900 dark:text-white">{conv?.outcome_action || "Pending resolution"}</span>
                  </div>
                </div>

                {sh.payment_link && (
                  <div className="mt-2 text-xs text-slate-600 dark:text-neutral-300">
                    <span className="text-slate-500 dark:text-neutral-400">TMS Payment Link:</span>{" "}
                    <span className="font-mono text-indigo-700 dark:text-emerald-400 break-all">{sh.payment_link}</span>
                  </div>
                )}
              </div>

              {/* Conversation & Manual Controls Grid */}
              <div className="grid grid-cols-1 xl:grid-cols-12 gap-4">
                {/* Conversation Pane */}
                <div className="xl:col-span-7 bg-white dark:bg-[#0a0a0a] border border-slate-200 dark:border-neutral-800 rounded-md flex flex-col">
                  <div className="px-4 py-2.5 border-b border-slate-200 dark:border-neutral-800 flex items-center justify-between">
                    <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-600 dark:text-neutral-400">
                      Conversation Transcript
                    </h3>
                    <span className="text-[11px] text-slate-500 dark:text-neutral-400 font-mono">
                      Lang: {conv?.active_language || "en"}
                    </span>
                  </div>

                  <div className="p-4 space-y-2.5 max-h-[340px] overflow-y-auto bg-slate-50/50 dark:bg-black">
                    {detail.messages.length === 0 ? (
                      <div className="text-xs text-slate-500 dark:text-neutral-400 text-center py-6">No messages yet.</div>
                    ) : (
                      detail.messages.map((m) => {
                        const isCustomer = m.sender_type === "customer";
                        return (
                          <div
                            key={m.id}
                            className={`flex flex-col ${isCustomer ? "items-start" : "items-end"}`}
                          >
                            <div
                              className={`max-w-[85%] rounded px-3 py-2 text-xs border ${
                                isCustomer
                                  ? "bg-white dark:bg-[#111111] border-slate-200 dark:border-neutral-800 text-slate-900 dark:text-white"
                                  : m.sender_type === "operator"
                                  ? "bg-indigo-50 dark:bg-[#141414] border-indigo-200 dark:border-emerald-700 text-slate-900 dark:text-white"
                                  : "bg-slate-900 dark:bg-neutral-800 border-slate-900 dark:border-neutral-600 text-white"
                              }`}
                            >
                              <div className="text-[10px] opacity-75 mb-0.5 flex items-center justify-between gap-3">
                                <span className="uppercase font-semibold">
                                  {m.sender_type} · {m.channel_source}
                                </span>
                                <span>
                                  {m.delivery_telemetry_source === "simulated" ? "Simulated" : "BSP Verified"}
                                </span>
                              </div>
                              <p className="whitespace-pre-wrap">{m.text}</p>
                            </div>
                          </div>
                        );
                      })
                    )}
                  </div>

                  {canOperate && conv && (
                    <form onSubmit={handleOperatorReply} className="p-3 border-t border-slate-200 dark:border-neutral-800 flex gap-2">
                      <input
                        type="text"
                        value={operatorDraft}
                        disabled={!isHumanActive || isOptedOut || opBusy}
                        onChange={(e) => setOperatorDraft(e.target.value)}
                        placeholder={
                          isOptedOut
                            ? "Opted out (STOP) — replies blocked"
                            : isHumanActive
                            ? "Send operator reply to customer..."
                            : "Click Take Over to reply manually..."
                        }
                        className="flex-1 rounded border border-slate-300 dark:border-neutral-700 bg-white dark:bg-black px-3 py-1.5 text-xs text-slate-900 dark:text-white disabled:bg-slate-100 dark:disabled:bg-neutral-900"
                      />
                      <button
                        type="submit"
                        disabled={!isHumanActive || isOptedOut || opBusy || !operatorDraft.trim()}
                        className="inline-flex items-center gap-1 rounded bg-slate-900 dark:bg-white px-3 py-1.5 text-xs font-medium text-white dark:text-black hover:bg-slate-800 dark:hover:bg-neutral-200 disabled:opacity-40"
                      >
                        <Send className="w-3.5 h-3.5" />
                        Send
                      </button>
                    </form>
                  )}
                </div>

                {/* Policy-Guarded Manual Actions + Timeline */}
                <div className="xl:col-span-5 space-y-4">
                  <div className="bg-white dark:bg-[#0a0a0a] border border-slate-200 dark:border-neutral-800 rounded-md p-4 space-y-2.5">
                    <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-600 dark:text-neutral-400">
                      Policy-Guarded Manual Actions
                    </h3>
                    {!canOperate ? (
                      <p className="text-xs text-slate-500 dark:text-neutral-400">
                        Manual TMS writes require NDR Agent or Operations Head role.
                      </p>
                    ) : (
                      <div className="grid grid-cols-1 gap-1.5">
                        <button
                          type="button"
                          disabled={isOptedOut || hasInflightWrite || hasTerminalWrite}
                          onClick={() => setActiveManualAction("reattempt")}
                          className="w-full text-left rounded border border-slate-200 dark:border-neutral-800 bg-white dark:bg-black text-slate-900 dark:text-white px-3 py-2 text-xs font-medium hover:bg-slate-50 dark:hover:bg-neutral-900 disabled:opacity-40"
                        >
                          Schedule Reattempt (IST / Non-Sunday)
                        </button>
                        <button
                          type="button"
                          disabled={isOptedOut || hasInflightWrite || hasTerminalWrite}
                          onClick={() => setActiveManualAction("address")}
                          className="w-full text-left rounded border border-slate-200 dark:border-neutral-800 bg-white dark:bg-black text-slate-900 dark:text-white px-3 py-2 text-xs font-medium hover:bg-slate-50 dark:hover:bg-neutral-900 disabled:opacity-40"
                        >
                          Update Address (Pincode Serviceability Check)
                        </button>
                        <button
                          type="button"
                          disabled={isOptedOut || hasInflightWrite || hasTerminalWrite}
                          onClick={() => setActiveManualAction("payment-mode")}
                          className="w-full text-left rounded border border-slate-200 dark:border-neutral-800 bg-white dark:bg-black text-slate-900 dark:text-white px-3 py-2 text-xs font-medium hover:bg-slate-50 dark:hover:bg-neutral-900 disabled:opacity-40"
                        >
                          Switch COD to Prepaid
                        </button>
                        <button
                          type="button"
                          disabled={isOptedOut || hasInflightWrite || hasTerminalWrite}
                          onClick={() => setActiveManualAction("rto")}
                          className="w-full text-left rounded border border-slate-200 dark:border-neutral-800 bg-white dark:bg-black text-slate-900 dark:text-white px-3 py-2 text-xs font-medium hover:bg-slate-50 dark:hover:bg-neutral-900 disabled:opacity-40"
                        >
                          Mark RTO (Explicit Refusal)
                        </button>
                        <button
                          type="button"
                          disabled={isOptedOut}
                          onClick={() => setActiveManualAction("opt-out")}
                          className="w-full text-left rounded border border-rose-200 dark:border-rose-700 bg-white dark:bg-black text-rose-700 dark:text-rose-400 px-3 py-2 text-xs font-medium hover:bg-rose-50 dark:hover:bg-rose-950 disabled:opacity-40"
                        >
                          Record Opt-Out (STOP — Irreversible)
                        </button>
                      </div>
                    )}
                  </div>

                  {/* Timeline */}
                  <div className="bg-white dark:bg-[#0a0a0a] border border-slate-200 dark:border-neutral-800 rounded-md p-4">
                    <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-600 dark:text-neutral-400 mb-3">
                      Audited Shipment Timeline ({detail.timeline.length})
                    </h3>
                    <ol className="space-y-2 max-h-[240px] overflow-y-auto text-xs">
                      {detail.timeline.map((ev) => (
                        <li key={ev.id} className="border-l-2 border-slate-200 dark:border-neutral-700 pl-2.5 py-0.5">
                          <div className="flex items-center justify-between gap-2">
                            <span className="font-medium text-slate-800 dark:text-white">{ev.event_type}</span>
                            <span className="font-mono text-[10px] text-slate-400 dark:text-neutral-500">
                              {new Date(ev.created_at).toLocaleTimeString()}
                            </span>
                          </div>
                          <div className="text-[11px] text-slate-500 dark:text-neutral-400">
                            {ev.actor_type} {ev.actor_role ? `(${ev.actor_role})` : ""}
                          </div>
                        </li>
                      ))}
                    </ol>
                  </div>
                </div>
              </div>
            </>
          ) : null}
        </section>
      </div>

      {/* Resume AI Modal */}
      {showResumeModal && conv && (
        <div
          role="dialog"
          aria-modal="true"
          aria-label="Resume AI Automation"
          className="fixed inset-0 z-50 bg-slate-900/50 dark:bg-black/80 flex items-center justify-center p-4"
        >
          <div className="bg-white dark:bg-[#0a0a0a] border border-slate-200 dark:border-neutral-700 rounded-md max-w-md w-full p-4 space-y-3">
            <h3 className="text-sm font-semibold text-slate-900 dark:text-white">Resume AI Automation</h3>
            <p className="text-xs text-slate-600 dark:text-neutral-300">
              Confirm context before handing conversation control back to the AI orchestrator. Opted-out, closed, and terminally written shipments are blocked server-side (`409 Conflict`).
            </p>
            {resumeError && (
              <div role="alert" className="rounded border border-rose-200 dark:border-rose-700 bg-rose-50 dark:bg-rose-950 px-3 py-2 text-xs text-rose-800 dark:text-rose-200">
                {resumeError}
              </div>
            )}
            <form onSubmit={handleResumeSubmit} className="space-y-3">
              <div>
                <label htmlFor="resume-summary" className="block text-xs font-medium text-slate-700 dark:text-neutral-200 mb-1">
                  Context Summary (required)
                </label>
                <input
                  id="resume-summary"
                  type="text"
                  required
                  minLength={3}
                  value={resumeSummary}
                  onChange={(e) => setResumeSummary(e.target.value)}
                  placeholder="Clarified customer query; customer choosing slot"
                  className="w-full rounded border border-slate-300 dark:border-neutral-700 bg-white dark:bg-black px-2.5 py-1.5 text-xs text-slate-900 dark:text-white"
                />
              </div>
              <div className="flex justify-end gap-2">
                <button
                  type="button"
                  onClick={() => setShowResumeModal(false)}
                  className="rounded border border-slate-300 dark:border-neutral-700 px-3 py-1.5 text-xs font-medium text-slate-700 dark:text-neutral-200 hover:bg-slate-50 dark:hover:bg-neutral-900"
                >
                  Cancel
                </button>
                <button
                  type="submit"
                  disabled={opBusy}
                  className="inline-flex items-center gap-1 rounded bg-slate-900 dark:bg-white px-3 py-1.5 text-xs font-medium text-white dark:text-black hover:bg-slate-800 dark:hover:bg-neutral-200"
                >
                  <Check className="w-3.5 h-3.5" />
                  Confirm Resume AI
                </button>
              </div>
            </form>
          </div>
        </div>
      )}

      {/* Manual Action Confirmation Modal */}
      {activeManualAction && sh && (
        <ManualActionModal
          awb={sh.awb}
          action={activeManualAction}
          defaultCity={sh.city}
          onClose={() => setActiveManualAction(null)}
          onCompleted={() => {
            setActiveManualAction(null);
            void Promise.all([fetchQueue(), fetchDetail(sh.awb)]);
          }}
        />
      )}
    </div>
  );
};
