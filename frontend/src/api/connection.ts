// Lane C (phone link): when dot.auremcto.com is slow/disconnected
// on the phone, a raw "TypeError: Failed to fetch" / "HTTP 502"
// must never show. This is the one place for it: connection status
// (for the indicator), timeout, and bounded retry with backoff for
// idempotent GET/HEAD only. POST/PUT/DELETE are NOT auto-retried —
// a duplicate message/row could be created; double-taps are stopped
// by client.ts's in-flight dedupe. Colours untouched: this only
// provides status text, the pill uses the old classes.

export type ConnectionStatus = "online" | "slow" | "reconnecting" | "offline";

export const OFFLINE_MESSAGE =
  "Could not reach the Dot server — Dot is off or restarting. " +
  "Wait a few seconds and try again; what you typed is still " +
  "in the box, it is not lost.";

export const UPDATE_MESSAGE =
  "No reply from Dot — the PC is off or Dot is updating/" +
  "restarting. It will reconnect on its own in a little while; " +
  "do not close the page, what you typed is not lost.";

export const SERVER_MESSAGE =
  "Something went wrong in the Dot server — wait a little and " +
  "try again. What you typed is not lost.";

let status: ConnectionStatus =
  typeof navigator !== "undefined" && navigator.onLine === false
    ? "offline"
    : "online";
const listeners = new Set<(s: ConnectionStatus) => void>();

export function getConnectionStatus(): ConnectionStatus {
  return status;
}

export function setConnectionStatus(next: ConnectionStatus): void {
  if (next === status) return;
  status = next;
  listeners.forEach((fn) => fn(status));
}

export function subscribeConnection(
  fn: (s: ConnectionStatus) => void,
): () => void {
  listeners.add(fn);
  return () => listeners.delete(fn);
}

export function resetConnectionForTests(): void {
  status = "online";
}

/** 700ms, 1.4s, 2.8s … cap 5s. Deterministic (test-friendly). */
export function backoffMs(attempt: number): number {
  return Math.min(700 * 2 ** Math.max(0, attempt - 1), 5000);
}

const RETRY_STATUSES = new Set([429, 502, 503, 504]);
export const GATEWAY_STATUSES = new Set([502, 503, 504]);

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

/**
 * fetch + timeout + (GET/HEAD only) retry/backoff.
 * - The caller's AbortSignal always wins, the status does not change.
 * - On timeout/network/502/503/504/429 a GET is tried again
 *   (4 attempts in all); in between the status is "reconnecting".
 * - On final failure the status is "offline" and the real error is
 *   thrown; the caller turns it into friendly English.
 * - On success "online" ("slow" if it took over 4s).
 */
export async function fetchWithRetry(
  path: string,
  init?: RequestInit,
  timeoutMs?: number,
): Promise<Response> {
  const method = (init?.method ?? "GET").toUpperCase();
  const retryable = method === "GET" || method === "HEAD";
  const attempts = retryable ? 4 : 1;
  const limit = timeoutMs ?? (retryable ? 12_000 : 60_000);
  const started = Date.now();
  let lastError: unknown = new Error(OFFLINE_MESSAGE);

  for (let attempt = 1; attempt <= attempts; attempt++) {
    if (attempt > 1) {
      setConnectionStatus("reconnecting");
      await sleep(backoffMs(attempt - 1));
    }
    const ctrl = new AbortController();
    const caller = init?.signal;
    const onCallerAbort = () => ctrl.abort();
    if (caller) {
      if (caller.aborted) throw new DOMException("Aborted", "AbortError");
      caller.addEventListener("abort", onCallerAbort, { once: true });
    }
    const timer = setTimeout(() => ctrl.abort(), limit);
    try {
      const r = await fetch(path, { ...init, signal: ctrl.signal });
      if (retryable && RETRY_STATUSES.has(r.status) && attempt < attempts) {
        lastError = new Error(`HTTP ${r.status} on ${path}`);
        continue;
      }
      if (GATEWAY_STATUSES.has(r.status)) {
        setConnectionStatus("offline");
      } else if (r.status < 500) {
        setConnectionStatus(Date.now() - started > 4000 ? "slow" : "online");
      }
      return r;
    } catch (e) {
      if (caller?.aborted) throw e;
      // A timeout also lands here (AbortError without a caller) —
      // that is also "no reply", worth a retry (on GET).
      lastError = e;
      if (attempt >= attempts) break;
    } finally {
      clearTimeout(timer);
      caller?.removeEventListener("abort", onCallerAbort);
    }
  }
  setConnectionStatus("offline");
  throw lastError;
}
