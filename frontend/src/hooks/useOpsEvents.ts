import { useEffect, useRef, useState } from "react";

const SSE_EVENT_TYPES = [
  "ndr.ingested",
  "message.created",
  "conversation.updated",
  "escalation.created",
  "tms_write.updated",
  "metrics.updated",
] as const;

export function useOpsEvents(
  enabled: boolean,
  onEvent: (eventType: string, payload: Record<string, unknown>) => void
) {
  const [sseConnected, setSseConnected] = useState(false);
  const onEventRef = useRef(onEvent);
  onEventRef.current = onEvent;

  useEffect(() => {
    if (!enabled) {
      setSseConnected(false);
      return;
    }

    let closed = false;
    let es: EventSource | null = null;
    let fallbackTimer: number | null = null;

    const startFallback = () => {
      if (fallbackTimer !== null) return;
      fallbackTimer = window.setInterval(() => {
        onEventRef.current("polling.tick", {});
      }, 4000);
    };

    const stopFallback = () => {
      if (fallbackTimer !== null) {
        window.clearInterval(fallbackTimer);
        fallbackTimer = null;
      }
    };

    if (typeof EventSource !== "undefined") {
      es = new EventSource("/api/sse/ops", { withCredentials: true });
      es.addEventListener("connected", () => {
        if (closed) return;
        setSseConnected(true);
        stopFallback();
      });
      es.onopen = () => {
        if (closed) return;
        setSseConnected(true);
        stopFallback();
      };
      es.onerror = () => {
        if (closed) return;
        setSseConnected(false);
        startFallback();
      };
      for (const evType of SSE_EVENT_TYPES) {
        es.addEventListener(evType, (e: Event) => {
          if (closed) return;
          const msgEv = e as MessageEvent<string>;
          try {
            const parsed = JSON.parse(msgEv.data || "{}") as Record<string, unknown>;
            onEventRef.current(evType, parsed);
          } catch {
            onEventRef.current(evType, {});
          }
        });
      }
    } else {
      startFallback();
    }

    return () => {
      closed = true;
      stopFallback();
      if (es) {
        es.close();
      }
    };
  }, [enabled]);

  return { sseConnected };
}
