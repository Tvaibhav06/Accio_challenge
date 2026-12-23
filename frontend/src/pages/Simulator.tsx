import React, { useCallback, useEffect, useState } from "react";
import { Check, CheckCheck, MessageSquarePlus, Search, Send } from "lucide-react";
import { StatusBadge } from "../components/badges/StatusBadge";
import { ApiError, simulatorApi } from "../services/api";
import type { SimulatorConversationResponse, SimulatorShipmentItem } from "../types";

interface SimulatorProps {
  initialAwb: string | null;
  refreshSignal: number;
}

export const Simulator: React.FC<SimulatorProps> = ({ initialAwb, refreshSignal }) => {
  const [search, setSearch] = useState("");
  const [shipments, setShipments] = useState<SimulatorShipmentItem[]>([]);
  const [activeConv, setActiveConv] = useState<SimulatorConversationResponse | null>(null);
  const [composer, setComposer] = useState("");
  const [sending, setSending] = useState(false);
  const [creatingNdr, setCreatingNdr] = useState(false);
  const [newReason, setNewReason] = useState("CUSTOMER_NOT_REACHABLE");
  const [newLang, setNewLang] = useState("en");
  const [newName, setNewName] = useState("Kavya Sharma");
  const [error, setError] = useState<string | null>(null);

  const loadList = useCallback(async () => {
    try {
      const res = await simulatorApi.searchShipments(search);
      setShipments(res.items);
    } catch (err) {
      setError(err instanceof ApiError ? err.detail : "Failed to load simulator shipments");
    }
  }, [search]);

  useEffect(() => {
    void loadList();
  }, [loadList]);

  const openAwb = useCallback(async (awb: string) => {
    setError(null);
    try {
      const conv = await simulatorApi.openConversation(awb);
      setActiveConv(conv);
    } catch (err) {
      setError(err instanceof ApiError ? err.detail : "Failed to open conversation");
    }
  }, []);

  useEffect(() => {
    if (initialAwb) {
      void openAwb(initialAwb);
    }
  }, [initialAwb, openAwb]);

  // Refresh active transcript cleanly on SSE signal
  useEffect(() => {
    if (activeConv?.awb && refreshSignal > 0) {
      void openAwb(activeConv.awb);
    }
  }, [refreshSignal, activeConv?.awb, openAwb]);

  const submitCustomerText = async (text: string) => {
    if (!activeConv || !text.trim() || sending || activeConv.opted_out) return;
    setSending(true);
    setError(null);
    try {
      const res = await simulatorApi.sendMessage(activeConv.conversation_id, text.trim());
      setActiveConv((prev) =>
        prev
          ? {
              ...prev,
              status: res.status,
              control_mode: res.control_mode,
              active_language: res.active_language,
              opted_out: res.opted_out,
              messages: res.transcript,
              quick_replies: res.quick_replies,
            }
          : prev
      );
      setComposer("");
      void loadList();
    } catch (err) {
      setError(
        err instanceof ApiError
          ? err.detail
          : "Delivery system unavailable right now; no unverified confirmation was sent."
      );
    } finally {
      setSending(false);
    }
  };

  const handleCreateNdr = async (e: React.FormEvent) => {
    e.preventDefault();
    if (creatingNdr) return;
    setCreatingNdr(true);
    setError(null);
    try {
      const created = await simulatorApi.createSandboxNdr({
        reason_code: newReason,
        language: newLang,
        customer_name: newName,
      });
      await loadList();
      await openAwb(created.awb);
    } catch (err) {
      setError(err instanceof ApiError ? err.detail : "Unable to create sandbox NDR");
    } finally {
      setCreatingNdr(false);
    }
  };

  return (
    <div className="flex-1 grid grid-cols-1 lg:grid-cols-12 min-h-0">
      {/* Left: Shipment Selector & Sandbox NDR Launcher */}
      <aside className="lg:col-span-5 xl:col-span-4 bg-white dark:bg-[#0a0a0a] border-r border-slate-200 dark:border-neutral-800 flex flex-col min-h-0">
        <div className="p-4 border-b border-slate-200 dark:border-neutral-800 space-y-3">
          <div>
            <h2 className="text-sm font-semibold text-slate-900 dark:text-white">Customer Chat Simulator</h2>
            <p className="text-[11px] text-slate-500 dark:text-neutral-400">
              All messages use the production conversation engine shared with <code>/api/eval/*</code>.
            </p>
          </div>

          <div className="relative">
            <Search className="w-3.5 h-3.5 text-slate-400 dark:text-neutral-500 absolute left-2.5 top-2.5" />
            <input
              type="text"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder="Search AWB..."
              aria-label="Search simulator shipments"
              className="w-full rounded border border-slate-300 dark:border-neutral-700 bg-white dark:bg-black pl-8 pr-3 py-1.5 text-xs text-slate-900 dark:text-white"
            />
          </div>

          {/* Sandbox NDR Creator */}
          <form onSubmit={handleCreateNdr} className="rounded border border-slate-200 dark:border-neutral-800 bg-slate-50 dark:bg-[#111111] p-3 space-y-2">
            <div className="text-[11px] font-semibold uppercase tracking-wider text-slate-600 dark:text-neutral-300 flex items-center gap-1.5">
              <MessageSquarePlus className="w-3.5 h-3.5" />
              Create Fresh Sandbox NDR
            </div>
            <div className="grid grid-cols-2 gap-2">
              <select
                aria-label="Sandbox NDR reason"
                value={newReason}
                onChange={(e) => setNewReason(e.target.value)}
                className="rounded border border-slate-300 dark:border-neutral-700 bg-white dark:bg-black px-2 py-1 text-xs text-slate-900 dark:text-white"
              >
                <option value="CUSTOMER_NOT_REACHABLE">Not Reachable</option>
                <option value="ADDRESS_ISSUE">Address Issue</option>
                <option value="FUTURE_DELIVERY_REQUESTED">Future Delivery</option>
                <option value="COD_NOT_READY">COD Not Ready</option>
                <option value="CUSTOMER_REFUSED">Customer Refused</option>
              </select>
              <select
                aria-label="Sandbox NDR language"
                value={newLang}
                onChange={(e) => setNewLang(e.target.value)}
                className="rounded border border-slate-300 dark:border-neutral-700 bg-white dark:bg-black px-2 py-1 text-xs text-slate-900 dark:text-white"
              >
                <option value="en">English (en)</option>
                <option value="hi">Hindi (hi)</option>
                <option value="ta">Tamil (ta)</option>
              </select>
            </div>
            <div className="flex gap-2">
              <input
                type="text"
                value={newName}
                onChange={(e) => setNewName(e.target.value)}
                placeholder="Customer Name"
                className="flex-1 rounded border border-slate-300 dark:border-neutral-700 bg-white dark:bg-black px-2 py-1 text-xs text-slate-900 dark:text-white"
              />
              <button
                type="submit"
                disabled={creatingNdr}
                className="rounded bg-slate-900 dark:bg-white px-2.5 py-1 text-xs font-medium text-white dark:text-black hover:bg-slate-800 dark:hover:bg-neutral-200 disabled:opacity-50"
              >
                {creatingNdr ? "Creating..." : "Create"}
              </button>
            </div>
          </form>
        </div>

        <div className="flex-1 overflow-y-auto divide-y divide-slate-100 dark:divide-neutral-800">
          {shipments.map((s) => (
            <button
              key={s.awb}
              type="button"
              onClick={() => void openAwb(s.awb)}
              className={`w-full text-left px-4 py-2.5 hover:bg-slate-50 dark:hover:bg-neutral-900 ${
                activeConv?.awb === s.awb ? "bg-slate-100 dark:bg-neutral-900 border-l-2 border-l-emerald-500" : ""
              }`}
            >
              <div className="flex items-center justify-between text-xs">
                <span className="font-mono font-semibold text-slate-900 dark:text-white">{s.awb}</span>
                {s.conversation_status && <StatusBadge value={s.conversation_status} />}
              </div>
              <div className="mt-0.5 flex items-center justify-between text-[11px] text-slate-500 dark:text-neutral-400">
                <span>{s.brand} · {s.customer_first_name} ({s.phone_masked})</span>
                <span>{s.reason_code?.replace(/_/g, " ")}</span>
              </div>
            </button>
          ))}
        </div>
      </aside>

      {/* Right: WhatsApp-Styled Chat Simulator */}
      <section className="lg:col-span-7 xl:col-span-8 bg-slate-100 dark:bg-black flex items-center justify-center p-3 lg:p-6 min-h-0">
        {!activeConv ? (
          <div className="text-center max-w-sm space-y-2">
            <div className="text-sm font-medium text-slate-700 dark:text-white">Select or create an AWB to begin</div>
            <p className="text-xs text-slate-500 dark:text-neutral-400">
              Test English, Roman Hinglish, Devanagari Hindi, or Tamil script live with synchronized TMS updates.
            </p>
          </div>
        ) : (
          <div className="w-full max-w-md h-[640px] max-h-[82vh] bg-[#efeae2] dark:bg-black border border-slate-300 dark:border-neutral-700 rounded-md shadow-sm flex flex-col overflow-hidden">
            {/* WhatsApp Header */}
            <div className="bg-[#075e54] dark:bg-[#0a0a0a] dark:border-b dark:border-neutral-800 text-white px-4 py-3 flex items-center justify-between gap-2">
              <div className="min-w-0">
                <div className="flex items-center gap-2">
                  <span className="text-sm font-semibold truncate">{activeConv.brand} Delivery Support</span>
                </div>
                <div className="text-[11px] text-emerald-100 dark:text-neutral-400 truncate font-mono">
                  {activeConv.awb} · {activeConv.customer_first_name} ({activeConv.phone_masked}) · {activeConv.active_language}
                </div>
              </div>
              <span className="shrink-0 rounded bg-emerald-900/70 dark:bg-emerald-950 border border-emerald-400/30 dark:border-emerald-700 px-2 py-0.5 text-[10px] font-medium dark:text-emerald-300">
                Simulator Mode
              </span>
            </div>

            {/* Simulator Telemetry Notice */}
            <div className="bg-amber-50 dark:bg-[#111111] border-b border-amber-200 dark:border-neutral-800 px-3 py-1.5 text-[11px] text-amber-900 dark:text-amber-300 flex items-center justify-between">
              <span>Delivery indicators are <strong>simulated</strong> (not live WhatsApp BSP webhooks)</span>
              <span className="font-mono uppercase text-[10px] text-amber-900 dark:text-neutral-300">{activeConv.control_mode}</span>
            </div>

            {error && (
              <div role="alert" className="bg-rose-50 dark:bg-rose-950 border-b border-rose-200 dark:border-rose-700 px-3 py-2 text-xs text-rose-800 dark:text-rose-200">
                {error}
              </div>
            )}

            {/* Chat Messages */}
            <div className="flex-1 overflow-y-auto p-3 space-y-2">
              {activeConv.messages.map((m) => {
                const isCust = m.sender_type === "customer";
                return (
                  <div key={m.id} className={`flex ${isCust ? "justify-end" : "justify-start"}`}>
                    <div
                      className={`max-w-[82%] rounded-md px-3 py-2 text-xs shadow-sm ${
                        isCust
                          ? "bg-[#d9fdd3] dark:bg-[#064e3b] dark:border dark:border-emerald-700/70 text-slate-900 dark:text-white"
                          : "bg-white dark:bg-[#121212] dark:border dark:border-neutral-800 text-slate-900 dark:text-white"
                      }`}
                    >
                      {!isCust && (
                        <div className="text-[10px] font-semibold text-emerald-800 dark:text-emerald-400 mb-0.5">
                          {m.sender_type === "operator" ? "Human Agent" : "Dellivery Assistant"}
                        </div>
                      )}
                      <p className="whitespace-pre-wrap leading-relaxed">{m.text}</p>
                      <div className="mt-1 flex items-center justify-end gap-1 text-[10px] text-slate-500 dark:text-neutral-400">
                        <span>{new Date(m.created_at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}</span>
                        <span title={`Telemetry: ${m.delivery_telemetry_source}`}>
                          {m.delivery_status === "delivered" ? (
                            <CheckCheck className="w-3 h-3 text-sky-600 dark:text-emerald-400 inline" />
                          ) : (
                            <Check className="w-3 h-3 text-slate-400 dark:text-neutral-500 inline" />
                          )}
                        </span>
                        <span className="text-[9px] uppercase text-slate-400 dark:text-neutral-500">sim</span>
                      </div>
                    </div>
                  </div>
                );
              })}

              {sending && (
                <div className="flex justify-start">
                  <div className="bg-white dark:bg-[#121212] dark:border dark:border-neutral-800 rounded-md px-3 py-2 text-xs text-slate-500 dark:text-neutral-300 shadow-sm">
                    Agent is typing & verifying with TMS...
                  </div>
                </div>
              )}
            </div>

            {/* Quick-Reply Chips (submit ordinary plain text via shared engine) */}
            {!activeConv.opted_out && activeConv.quick_replies.length > 0 && (
              <div className="px-3 py-2 bg-[#f0f2f5] dark:bg-[#0a0a0a] border-t border-slate-200 dark:border-neutral-800 flex items-center gap-1.5 overflow-x-auto">
                {activeConv.quick_replies.map((chip) => (
                  <button
                    key={chip}
                    type="button"
                    disabled={sending}
                    onClick={() => void submitCustomerText(chip)}
                    className="shrink-0 rounded-full border border-emerald-700/30 dark:border-emerald-600/60 bg-white dark:bg-black hover:bg-emerald-50 dark:hover:bg-neutral-900 px-2.5 py-1 text-[11px] font-medium text-emerald-900 dark:text-emerald-300"
                  >
                    {chip}
                  </button>
                ))}
              </div>
            )}

            {/* Composer */}
            <form
              onSubmit={(e) => {
                e.preventDefault();
                void submitCustomerText(composer);
              }}
              className="p-2.5 bg-[#f0f2f5] dark:bg-[#0a0a0a] border-t border-slate-200 dark:border-neutral-800 flex items-center gap-2"
            >
              <input
                type="text"
                value={composer}
                disabled={sending || activeConv.opted_out}
                onChange={(e) => setComposer(e.target.value)}
                placeholder={
                  activeConv.opted_out
                    ? "Opted out (STOP) — conversation locked"
                    : "Type a message in English, Hinglish, हिंदी, or தமிழ்..."
                }
                aria-label="Customer message input"
                className="flex-1 rounded-full border border-slate-300 dark:border-neutral-700 bg-white dark:bg-black px-3.5 py-2 text-xs text-slate-900 dark:text-white focus:outline-none focus:ring-1 focus:ring-emerald-500 disabled:bg-slate-100 dark:disabled:bg-neutral-900"
              />
              <button
                type="submit"
                disabled={sending || activeConv.opted_out || !composer.trim()}
                aria-label="Send customer message"
                className="w-9 h-9 rounded-full bg-[#075e54] dark:bg-emerald-600 text-white flex items-center justify-center hover:bg-[#064e46] dark:hover:bg-emerald-500 disabled:opacity-40"
              >
                <Send className="w-4 h-4" />
              </button>
            </form>
          </div>
        )}
      </section>
    </div>
  );
};
