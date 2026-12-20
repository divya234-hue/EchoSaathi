import { useCallback, useEffect, useRef, useState } from "react";
import type { ClientMsg, ServerMsg } from "./types";

/** `expired`, `replaced` and `refused` wait for the user; the rest reconnect. */
export type SocketState = "connecting" | "open" | "expired" | "replaced" | "refused";

const PROTOCOL = "echosaathi.v1";
/** Close codes that the server means: reconnecting at once would be wrong. */
const FINAL: Record<number, SocketState> = {
  4408: "expired",
  4409: "replaced",
  1008: "refused",
};
const MAX_DELAY_MS = 10_000;
/** Two seconds of audio. Beyond that the network is behind, and late speech is useless. */
const MAX_BUFFERED_BYTES = 64 * 1024;

/**
 * One socket with reconnection.
 *
 * `query` carries the call mode (`?mode=talk`) so the server knows, before the
 * first message, whether the page will send capture frames. `getTicket` is
 * given when the server requires sign-in: each attempt needs a fresh ticket,
 * because browsers cannot set headers on a WebSocket and a URL would be logged.
 */
export function useSocket(
  onMsg: (m: ServerMsg) => void,
  query = "",
  getTicket: (() => Promise<string>) | null = null,
) {
  const [state, setState] = useState<SocketState>("connecting");
  const [attempt, setAttempt] = useState(0);
  const ref = useRef<WebSocket | null>(null);
  const cb = useRef(onMsg);
  cb.current = onMsg;

  // biome-ignore lint/correctness/useExhaustiveDependencies: `attempt` re-runs this on reconnect
  useEffect(() => {
    let alive = true;
    let failures = 0;
    let timer: number | undefined;
    let pending = false;

    const retryLater = () => {
      if (!alive) return;
      setState("connecting");
      const longest = Math.min(MAX_DELAY_MS, 500 * 2 ** failures);
      failures += 1;
      // Jitter, so that a restarted server is not hit by every page at once.
      timer = window.setTimeout(connect, longest * (0.5 + Math.random() / 2));
    };

    const connect = async () => {
      window.clearTimeout(timer);
      if (pending || (ref.current && ref.current.readyState !== WebSocket.CLOSED)) return;
      pending = true;
      const protocols = [PROTOCOL];
      try {
        if (getTicket) protocols.push(`ticket.${await getTicket()}`);
      } catch {
        // A session that has ended unmounts this page; anything else may pass.
        return retryLater();
      } finally {
        pending = false;
      }
      if (!alive) return;
      const scheme = location.protocol === "https:" ? "wss" : "ws";
      const ws = new WebSocket(`${scheme}://${location.host}/ws${query}`, protocols);
      ref.current = ws;
      ws.onopen = () => setState("open");
      ws.onmessage = (event) => {
        if (!alive || typeof event.data !== "string") return;
        failures = 0;
        let message: ServerMsg;
        try {
          message = JSON.parse(event.data);
        } catch {
          return;
        }
        cb.current(message);
      };
      ws.onclose = (event) => {
        if (!alive) return;
        const final = FINAL[event.code];
        if (final) setState(final);
        else retryLater();
      };
    };

    const online = () => {
      failures = 0;
      void connect();
    };
    setState("connecting");
    void connect();
    window.addEventListener("online", online);
    return () => {
      alive = false;
      window.clearTimeout(timer);
      window.removeEventListener("online", online);
      ref.current?.close();
      ref.current = null;
    };
  }, [query, getTicket, attempt]);

  const reconnect = useCallback(() => setAttempt((n) => n + 1), []);

  /** False when the message could not be sent, so the page never pretends. */
  const send = useCallback((message: ClientMsg): boolean => {
    if (ref.current?.readyState !== WebSocket.OPEN) return false;
    ref.current.send(JSON.stringify(message));
    return true;
  }, []);

  const sendBytes = useCallback((data: ArrayBuffer) => {
    const ws = ref.current;
    if (ws?.readyState === WebSocket.OPEN && ws.bufferedAmount < MAX_BUFFERED_BYTES) ws.send(data);
  }, []);

  return { state, reconnect, send, sendBytes };
}
