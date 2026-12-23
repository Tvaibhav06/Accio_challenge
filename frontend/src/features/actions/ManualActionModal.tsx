import React, { useMemo, useState } from "react";
import { AlertTriangle, CheckCircle2, X } from "lucide-react";
import { ApiError, opsApi } from "../../services/api";

export type ManualActionKind = "reattempt" | "address" | "payment-mode" | "rto" | "opt-out";

interface ManualActionModalProps {
  awb: string;
  action: ManualActionKind;
  defaultCity?: string | null;
  onClose: () => void;
  onCompleted: () => void;
}

function validIstDateOptions(): Array<{ value: string; label: string }> {
  const now = new Date();
  const istStr = now.toLocaleDateString("en-CA", { timeZone: "Asia/Kolkata" });
  const [y, m, d] = istStr.split("-").map(Number);
  const options: Array<{ value: string; label: string }> = [];
  for (let off = 0; off <= 3; off++) {
    const cand = new Date(Date.UTC(y, m - 1, d + off));
    const day = cand.getUTCDay();
    const iso = cand.toISOString().slice(0, 10);
    const weekday = cand.toLocaleDateString("en-IN", { weekday: "short", timeZone: "UTC" });
    if (day !== 0) {
      options.push({
        value: iso,
        label: off === 0 ? `${iso} (${weekday}, Today)` : off === 1 ? `${iso} (${weekday}, Tomorrow)` : `${iso} (${weekday})`,
      });
    }
  }
  return options;
}

const ACTION_TITLES: Record<ManualActionKind, string> = {
  reattempt: "Schedule Delivery Reattempt",
  address: "Update Delivery Address",
  "payment-mode": "Switch COD to Prepaid",
  rto: "Confirm Return to Origin (RTO)",
  "opt-out": "Record Customer Opt-Out (STOP)",
};

export const ManualActionModal: React.FC<ManualActionModalProps> = ({
  awb,
  action,
  defaultCity,
  onClose,
  onCompleted,
}) => {
  const dateOpts = useMemo(() => validIstDateOptions(), []);
  const [step, setStep] = useState<"edit" | "confirm">("edit");
  const [date, setDate] = useState(dateOpts[0]?.value || "");
  const [slot, setSlot] = useState<"morning" | "afternoon" | "evening">("evening");
  const [note, setNote] = useState("");
  const [line1, setLine1] = useState("");
  const [landmark, setLandmark] = useState("");
  const [city, setCity] = useState(defaultCity || "Chennai");
  const [pincode, setPincode] = useState("");
  const [consent, setConsent] = useState(false);
  const [rtoReason, setRtoReason] = useState("Customer explicitly refused order");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const localValidationError = (): string | null => {
    if (action === "reattempt") {
      if (!date || !slot) return "Select a valid non-Sunday IST date and slot.";
    }
    if (action === "address") {
      if (!line1.trim() || !/\d/.test(line1)) return "Line 1 must include a house/flat/plot number.";
      if (!landmark.trim()) return "Landmark is required.";
      if (!city.trim()) return "City is required.";
      if (!/^\d{6}$/.test(pincode.trim())) return "Pincode must be a 6-digit number.";
    }
    if (action === "payment-mode" && !consent) {
      return "Explicit customer consent is required before switching COD to prepaid.";
    }
    if (action === "rto") {
      if (rtoReason.trim().length < 5 || rtoReason.toLowerCase().includes("no_reply")) {
        return "Provide explicit refusal/RTO reason (never auto-RTO for no_reply).";
      }
    }
    return null;
  };

  const handleReview = (e: React.FormEvent) => {
    e.preventDefault();
    const err = localValidationError();
    if (err) {
      setError(err);
      return;
    }
    setError(null);
    setStep("confirm");
  };

  const handleCommit = async () => {
    setSubmitting(true);
    setError(null);
    try {
      const payload: Record<string, unknown> = { confirm: true };
      if (action === "reattempt") {
        payload.date = date;
        payload.slot = slot;
        payload.note = note.trim() || undefined;
      } else if (action === "address") {
        payload.line1 = line1.trim();
        payload.landmark = landmark.trim();
        payload.city = city.trim();
        payload.pincode = pincode.trim();
      } else if (action === "payment-mode") {
        payload.customer_consent = consent;
      } else if (action === "rto") {
        payload.reason = rtoReason.trim();
      }
      await opsApi.manualAction(awb, action, payload);
      onCompleted();
    } catch (err) {
      setError(err instanceof ApiError ? err.detail : "TMS operation failed");
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label={ACTION_TITLES[action]}
      className="fixed inset-0 z-50 bg-slate-900/50 dark:bg-black/80 flex items-center justify-center p-4"
    >
      <div className="bg-white dark:bg-[#0a0a0a] border border-slate-200 dark:border-neutral-700 rounded-md shadow-lg max-w-md w-full overflow-hidden">
        <div className="px-4 py-3 border-b border-slate-200 dark:border-neutral-800 flex items-center justify-between">
          <div>
            <h3 className="text-sm font-semibold text-slate-900 dark:text-white">{ACTION_TITLES[action]}</h3>
            <p className="text-[11px] font-mono text-slate-500 dark:text-neutral-400">AWB: {awb}</p>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close modal"
            className="text-slate-400 hover:text-slate-700 dark:text-neutral-400 dark:hover:text-white"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        <div className="p-4 space-y-4">
          {error && (
            <div role="alert" className="rounded border border-rose-200 dark:border-rose-700 bg-rose-50 dark:bg-rose-950 px-3 py-2 text-xs text-rose-800 dark:text-rose-200">
              {error}
            </div>
          )}

          {step === "edit" ? (
            <form onSubmit={handleReview} className="space-y-3">
              {action === "reattempt" && (
                <>
                  <div>
                    <label htmlFor="ma-date" className="block text-xs font-medium text-slate-700 dark:text-neutral-200 mb-1">
                      Reattempt Date (IST, Today to +3 days, No Sundays)
                    </label>
                    <select
                      id="ma-date"
                      value={date}
                      onChange={(e) => setDate(e.target.value)}
                      className="w-full rounded border border-slate-300 dark:border-neutral-700 bg-white dark:bg-black text-slate-900 dark:text-white px-2.5 py-1.5 text-xs"
                    >
                      {dateOpts.map((o) => (
                        <option key={o.value} value={o.value}>
                          {o.label}
                        </option>
                      ))}
                    </select>
                  </div>
                  <div>
                    <label htmlFor="ma-slot" className="block text-xs font-medium text-slate-700 dark:text-neutral-200 mb-1">
                      Delivery Slot
                    </label>
                    <select
                      id="ma-slot"
                      value={slot}
                      onChange={(e) => setSlot(e.target.value as "morning" | "afternoon" | "evening")}
                      className="w-full rounded border border-slate-300 dark:border-neutral-700 bg-white dark:bg-black text-slate-900 dark:text-white px-2.5 py-1.5 text-xs"
                    >
                      <option value="morning">Morning</option>
                      <option value="afternoon">Afternoon</option>
                      <option value="evening">Evening</option>
                    </select>
                  </div>
                  <div>
                    <label htmlFor="ma-note" className="block text-xs font-medium text-slate-700 dark:text-neutral-200 mb-1">
                      Courier Note (optional)
                    </label>
                    <input
                      id="ma-note"
                      type="text"
                      value={note}
                      onChange={(e) => setNote(e.target.value)}
                      placeholder="Call customer 10 min prior"
                      className="w-full rounded border border-slate-300 dark:border-neutral-700 bg-white dark:bg-black text-slate-900 dark:text-white px-2.5 py-1.5 text-xs"
                    />
                  </div>
                </>
              )}

              {action === "address" && (
                <>
                  <div>
                    <label htmlFor="ma-line1" className="block text-xs font-medium text-slate-700 dark:text-neutral-200 mb-1">
                      Address Line 1 (with house/flat no)
                    </label>
                    <input
                      id="ma-line1"
                      type="text"
                      value={line1}
                      onChange={(e) => setLine1(e.target.value)}
                      placeholder="Flat 302, Adyar Towers"
                      className="w-full rounded border border-slate-300 dark:border-neutral-700 bg-white dark:bg-black text-slate-900 dark:text-white px-2.5 py-1.5 text-xs"
                    />
                  </div>
                  <div>
                    <label htmlFor="ma-landmark" className="block text-xs font-medium text-slate-700 dark:text-neutral-200 mb-1">
                      Landmark
                    </label>
                    <input
                      id="ma-landmark"
                      type="text"
                      value={landmark}
                      onChange={(e) => setLandmark(e.target.value)}
                      placeholder="Near Adyar Signal"
                      className="w-full rounded border border-slate-300 dark:border-neutral-700 bg-white dark:bg-black text-slate-900 dark:text-white px-2.5 py-1.5 text-xs"
                    />
                  </div>
                  <div className="grid grid-cols-2 gap-2">
                    <div>
                      <label htmlFor="ma-city" className="block text-xs font-medium text-slate-700 dark:text-neutral-200 mb-1">
                        City
                      </label>
                      <input
                        id="ma-city"
                        type="text"
                        value={city}
                        onChange={(e) => setCity(e.target.value)}
                        className="w-full rounded border border-slate-300 dark:border-neutral-700 bg-white dark:bg-black text-slate-900 dark:text-white px-2.5 py-1.5 text-xs"
                      />
                    </div>
                    <div>
                      <label htmlFor="ma-pin" className="block text-xs font-medium text-slate-700 dark:text-neutral-200 mb-1">
                        6-Digit Pincode
                      </label>
                      <input
                        id="ma-pin"
                        type="text"
                        maxLength={6}
                        value={pincode}
                        onChange={(e) => setPincode(e.target.value)}
                        placeholder="600020"
                        className="w-full rounded border border-slate-300 dark:border-neutral-700 bg-white dark:bg-black text-slate-900 dark:text-white px-2.5 py-1.5 text-xs font-mono"
                      />
                    </div>
                  </div>
                </>
              )}

              {action === "payment-mode" && (
                <label className="flex items-start gap-2 rounded border border-slate-200 dark:border-neutral-800 bg-slate-50 dark:bg-[#111111] p-3 text-xs text-slate-700 dark:text-neutral-200">
                  <input
                    type="checkbox"
                    checked={consent}
                    onChange={(e) => setConsent(e.target.checked)}
                    className="mt-0.5"
                  />
                  <span>
                    Customer explicitly consented to switch from COD to Prepaid and receive the TMS payment link.
                  </span>
                </label>
              )}

              {action === "rto" && (
                <div>
                  <label htmlFor="ma-rto" className="block text-xs font-medium text-slate-700 dark:text-neutral-200 mb-1">
                    Explicit Refusal / RTO Reason
                  </label>
                  <input
                    id="ma-rto"
                    type="text"
                    value={rtoReason}
                    onChange={(e) => setRtoReason(e.target.value)}
                    className="w-full rounded border border-slate-300 dark:border-neutral-700 bg-white dark:bg-black text-slate-900 dark:text-white px-2.5 py-1.5 text-xs"
                  />
                </div>
              )}

              {action === "opt-out" && (
                <div className="rounded border border-rose-200 dark:border-rose-700 bg-rose-50 dark:bg-rose-950 p-3 text-xs text-rose-900 dark:text-rose-200">
                  Recording an Opt-Out (STOP) permanently blocks all future AI and operator messages for this customer and invokes TMS <code>/opt-out</code>. It cannot be reversed.
                </div>
              )}

              <div className="pt-2 flex justify-end gap-2">
                <button
                  type="button"
                  onClick={onClose}
                  className="rounded border border-slate-300 dark:border-neutral-700 px-3 py-1.5 text-xs font-medium text-slate-700 dark:text-neutral-200 hover:bg-slate-50 dark:hover:bg-neutral-900"
                >
                  Cancel
                </button>
                <button
                  type="submit"
                  className="rounded bg-slate-900 dark:bg-white px-3 py-1.5 text-xs font-medium text-white dark:text-black hover:bg-slate-800 dark:hover:bg-neutral-200"
                >
                  Review & Confirm
                </button>
              </div>
            </form>
          ) : (
            <div className="space-y-3 text-xs">
              <div className="rounded border border-slate-200 dark:border-neutral-800 bg-slate-50 dark:bg-[#111111] p-3 space-y-1.5">
                <div className="flex items-center gap-1.5 font-semibold text-slate-900 dark:text-white">
                  <CheckCircle2 className="w-4 h-4 text-emerald-500" />
                  <span>Confirm TMS Write-Back</span>
                </div>
                <div><span className="text-slate-500 dark:text-neutral-400">AWB:</span> <span className="font-mono">{awb}</span></div>
                <div><span className="text-slate-500 dark:text-neutral-400">Action:</span> {ACTION_TITLES[action]}</div>
                {action === "reattempt" && (
                  <div><span className="text-slate-500 dark:text-neutral-400">Schedule:</span> {date} ({slot})</div>
                )}
                {action === "address" && (
                  <div><span className="text-slate-500 dark:text-neutral-400">Address:</span> {line1}, {landmark}, {city} - {pincode}</div>
                )}
                {action === "payment-mode" && (
                  <div><span className="text-slate-500 dark:text-neutral-400">Consent:</span> Explicit customer consent confirmed</div>
                )}
                {action === "rto" && (
                  <div><span className="text-slate-500 dark:text-neutral-400">Reason:</span> {rtoReason}</div>
                )}
              </div>

              <div className="flex items-start gap-2 rounded border border-amber-200 dark:border-amber-700 bg-amber-50 dark:bg-amber-950 p-2.5 text-[11px] text-amber-900 dark:text-amber-200">
                <AlertTriangle className="w-4 h-4 shrink-0 mt-0.5" />
                <span>
                  This executes an idempotent write through the shared Policy Engine & TMS Outbox and is permanently recorded in the shipment timeline.
                </span>
              </div>

              <div className="pt-1 flex justify-end gap-2">
                <button
                  type="button"
                  disabled={submitting}
                  onClick={() => setStep("edit")}
                  className="rounded border border-slate-300 dark:border-neutral-700 px-3 py-1.5 text-xs font-medium text-slate-700 dark:text-neutral-200 hover:bg-slate-50 dark:hover:bg-neutral-900"
                >
                  Back
                </button>
                <button
                  type="button"
                  disabled={submitting}
                  onClick={handleCommit}
                  className="rounded bg-slate-900 dark:bg-white px-3 py-1.5 text-xs font-medium text-white dark:text-black hover:bg-slate-800 dark:hover:bg-neutral-200 disabled:opacity-50"
                >
                  {submitting ? "Submitting to TMS..." : "Execute TMS Write"}
                </button>
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  );
};
