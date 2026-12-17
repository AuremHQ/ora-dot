// Lane C (phone link): dot.auremcto.com phone par slow/disconnect
// ho to raw "TypeError: Failed to fetch" / "HTTP 502" kabhi na
// dikhe. Yahan ek hi jagah hai: connection status (indicator ke
// liye), timeout, aur sirf idempotent GET/HEAD ka bounded retry
// backoff ke saath. POST/PUT/DELETE auto-retry NAHI hote —
// duplicate message/row ban sakta hai; double-tap client.ts ke
// in-flight dedupe se rukta hai. Colours untouched: ye sirf
// status text deta hai, pill purani classes use karti hai.

export type ConnectionStatus = "online" | "slow" | "reconnecting" | "offline";

export const OFFLINE_MESSAGE =
  "Dot server tak baat nahi pahunchi — Dot band hai ya restart " +
  "ho raha hai. Kuch second ruk kar dobara try karo; jo likha " +
  "tha wo box me hi hai, gaya nahi.";

export const UPDATE_MESSAGE =
  "Dot se jawab nahi aaya — PC band hai ya Dot update/restart " +
  "ho raha hai. Thodi der me khud jud jayega; page band mat karo, " +
  "jo likha tha wo gaya nahi.";

export const SERVER_MESSAGE =
  "Dot server me kuch gadbad ho gayi — thodi der ruk kar dobara " +
  "try karo. Jo likha tha wo gaya nahi.";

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
 * - Caller ka AbortSignal hamesha jeet-ta hai, status nahi badalta.
 * - Timeout/network/502/503/504/429 par GET dobara try hota hai
 *   (kul 4 attempts); beech me status "reconnecting".
 * - Final fail par status "offline" aur asal error throw hota hai;
 *   caller use friendly Hinglish me badalta hai.
 * - Success par "online" (4s se zyada laga to "slow").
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
      // Timeout bhi yahin aata hai (AbortError bina caller ke) —
      // wo bhi "jawab nahi aaya" hai, retry ke layak (GET par).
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
