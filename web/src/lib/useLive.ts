/** Live WebSocket hook (issue #39): connects to /api/v1/live and returns
 *  the latest payload — or null, in which case callers keep their 10 s
 *  polling (a broken WS must never blank the live view). Reconnects with
 *  backoff; sends a keepalive ping every 20 s. */

import { useEffect, useRef, useState } from "react";
import { apiFetch, auth } from "./api";
import { useDashboard } from "./state";

export interface LivePayload {
  ts: string;
  projects: { id: string; name: string; live: number }[];
  pages: { page: string; value: number }[];
  countries: { country: string; value: number }[];
}

export function useLive(): LivePayload | null {
  const { orgId } = useDashboard();
  const [payload, setPayload] = useState<LivePayload | null>(null);
  const attempts = useRef(0);

  useEffect(() => {
    let socket: WebSocket | null = null;
    let ping: ReturnType<typeof setInterval> | null = null;
    let retry: ReturnType<typeof setTimeout> | null = null;
    let closed = false;

    const connect = async () => {
      if (closed || !auth.token || !auth.orgId) return;
      const scheme = window.location.protocol === "https:" ? "wss" : "ws";
      let ticket: string;
      try {
        ({ ticket } = await apiFetch<{ ticket: string }>("/api/v1/live-ticket", { method: "POST" }));
      } catch {
        if (!closed) retry = setTimeout(connect, 10_000);
        return;
      }
      if (closed) return;
      socket = new WebSocket(`${scheme}://${window.location.host}/api/v1/live?ticket=${encodeURIComponent(ticket)}`);
      socket.onmessage = (event) => {
        attempts.current = 0;
        try {
          setPayload(JSON.parse(event.data) as LivePayload);
        } catch {
          /* malformed frame: ignore */
        }
      };
      socket.onclose = () => {
        if (ping) { clearInterval(ping); ping = null; }
        setPayload(null); // callers fall back to polling immediately
        if (closed) return;
        attempts.current += 1;
        const backoff = Math.min(30_000, 1000 * 2 ** attempts.current);
        retry = setTimeout(connect, backoff);
      };
      socket.onerror = () => socket?.close();
      ping = setInterval(() => {
        if (socket?.readyState === WebSocket.OPEN) socket.send("ping");
      }, 20_000);
    };

    setPayload(null);
    attempts.current = 0;
    void connect();
    return () => {
      closed = true;
      if (ping) clearInterval(ping);
      if (retry) clearTimeout(retry);
      socket?.close();
    };
  }, [orgId]);

  return payload;
}
