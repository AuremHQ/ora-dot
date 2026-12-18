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

function applyStatus(next: ConnectionStatus): void {
  if (next === status) return;
  status = next;
  listeners.forEach((fn) => fn(status));
}

// ----------------------------------------------------------------
// ONE connection state machine (Teji 2026-12-18 11:21, "sbb kuch
// fix kro batter way se"). Pehle teen alag sources the: header
// pill (har fetch ka sample), bottom Online pill (apna health
// poll), error banner — teen jagah ek hi baat, alag-alag time par,
// isliye fluctuation dikhta tha. Ab ek hi machine hai, ek hi
// display pill hai (OnlineLight), aur har input — fetch success/
// failure, health poll, browser online/offline — isi machine ko
// sample deta hai.
//
// Hysteresis dono taraf, sample-based (timer-based nahi):
// - slow me jaana: 2 slow samples lagataar. Ek slow fetch/poll
//   flicker hai; alternating slow/fast kabhi slow nahi dikhayega.
// - slow se wapas: 2 fast samples lagataar.
// - offline: browser offline / gateway 502 / final fetch failure
//   turant (asli proof hai); health poll fail ho to 2 lagataar
//   fail par offline (ek relay hiccup jhootha offline nahi).
// - offline se wapas: pehla success "reconnecting", dusra
//   lagataar success "online" — online/offline flap impossible.
// ----------------------------------------------------------------
let slowStreak = 0;
let fastStreak = 0;
let failStreak = 0;
let okStreak = 0;

export const HEALTH_SLOW_MS = 2500;
export const FETCH_SLOW_MS = 4000;

/** Ek successful reply ka sample. latencyMs = reply time. */
export function reportSuccess(
  latencyMs: number,
  slowMs: number = HEALTH_SLOW_MS,
): void {
  failStreak = 0;
  const slow = latencyMs > slowMs;
  if (status === "offline" || status === "reconnecting") {
    okStreak += 1;
    if (okStreak >= 2) {
      okStreak = 0;
      slowStreak = slow ? 1 : 0;
      fastStreak = slow ? 0 : 1;
      applyStatus(slow ? "slow" : "online");
    } else {
      applyStatus("reconnecting");
    }
    return;
  }
  okStreak = 0;
  if (slow) {
    slowStreak += 1;
    fastStreak = 0;
    if (slowStreak >= 2) applyStatus("slow");
  } else {
    fastStreak += 1;
    slowStreak = 0;
    if (status === "slow" && fastStreak >= 2) applyStatus("online");
  }
}

/** Ek failed reply ka sample. hard = pakka proof (gateway/final). */
export function reportFailure(hard = false): void {
  okStreak = 0;
  slowStreak = 0;
  fastStreak = 0;
  failStreak += 1;
  if (hard || failStreak >= 2) applyStatus("offline");
}

/** Retry chal raha hai / browser wapas online — sirf offline se
 * reconnecting; online/slow par koi change nahi (flicker nahi). */
export function reportReconnecting(): void {
  if (status === "offline") {
    okStreak = 0;
    applyStatus("reconnecting");
  }
}

/** Compat shim: purane callers ke liye, machine ke through hi. */
export function setConnectionStatus(next: ConnectionStatus): void {
  if (next === "slow") reportSuccess(FETCH_SLOW_MS + 1, FETCH_SLOW_MS);
  else if (next === "online") reportSuccess(0);
  else if (next === "offline") reportFailure(true);
  else reportReconnecting();
}

export function subscribeConnection(
  fn: (s: ConnectionStatus) => void,
): () => void {
  listeners.add(fn);
  return () => listeners.delete(fn);
}

export function resetConnectionForTests(): void {
  status = "online";
  slowStreak = 0;
  fastStreak = 0;
  failStreak = 0;
  okStreak = 0;
}

// Health monitor — machine ka heartbeat, ek hi jagah.
// Numbers (reason ke saath): phone link DERP relay se jata hai,
// latency aam taur par 600-1800ms, kabhi 3s se upar (2026-12-17
// live probe). Isliye:
// - timeout 6000ms: 3s wale slow reply se 2x headroom — slow
//   network jhootha offline nahi bolega, par asli offline 6s me
//   ek fail sample de dega.
// - interval 8000ms, pichla poll khatam hone ke BAAD ginna: pehle
//   setInterval 5s tha, 8s timeout ke saath polls overlap hote the
//   aur unke jawab race karke state flip karte the. Ab overlap
//   impossible hai, aur slow link par bojh bhi kam hai.
// - offline 2 lagataar fail par: asli offline zyada se zyada
//   ~20s me pakda jayega (6+8+6), browser offline/final fetch
//   failure turant offline karte hain.
export const HEALTH_POLL_MS = 8000;
export const HEALTH_TIMEOUT_MS = 6000;

let monitorStop: (() => void) | null = null;

export function startConnectionMonitor(): () => void {
  if (monitorStop) return monitorStop;
  let alive = true;
  let timer: ReturnType<typeof setTimeout> | null = null;
  let inFlight = false;

  const schedule = () => {
    if (!alive || timer !== null) return;
    timer = setTimeout(() => {
      timer = null;
      void poll();
    }, HEALTH_POLL_MS);
  };

  const poll = async () => {
    if (!alive || inFlight) return;
    inFlight = true;
    const controller = new AbortController();
    const abortTimer = setTimeout(
      () => controller.abort(),
      HEALTH_TIMEOUT_MS,
    );
    const started = Date.now();
    try {
      const r = await fetch("/api/health", {
        signal: controller.signal,
      });
      if (GATEWAY_STATUSES.has(r.status) || r.status >= 500) {
        throw new Error(`HTTP ${r.status}`);
      }
      if (!r.ok) {
        // 401/403/404: server ne jawab diya hai, sirf login ya
        // member gate laga hai (member ko /api/health 404 milta
        // hai, access.py). Ye "server band" nahi hai — pehle ye
        // light ko hamesha ke liye offline kar deta tha jabki
        // Dot zinda tha (Teji 2026-12-18 17:04 mobile).
        if (alive) reportSuccess(Date.now() - started);
        return;
      }
      const data = (await r.json()) as {
        status?: string;
        ollama_available?: boolean;
      };
      if (data.status !== "ok") throw new Error("health not ok");
      if (!alive) return;
      // Ollama down = slow sample (server hai, model nahi).
      reportSuccess(
        data.ollama_available
          ? Date.now() - started
          : HEALTH_SLOW_MS + 1,
      );
    } catch {
      if (alive) reportFailure(false);
    } finally {
      clearTimeout(abortTimer);
      inFlight = false;
      schedule();
    }
  };

  // Phone foreground wapas / browser online: frozen timer ka
  // intezaar mat karo, turant ek poll. In-flight guard se
  // overlap phir bhi impossible hai.
  const wake = () => {
    if (!alive) return;
    if (
      typeof document !== "undefined" &&
      document.visibilityState === "hidden"
    ) {
      return;
    }
    if (timer !== null) {
      clearTimeout(timer);
      timer = null;
    }
    void poll();
  };
  const off = () => reportFailure(true);
  const on = () => {
    reportReconnecting();
    wake();
  };
  const onVisible = () => wake();
  window.addEventListener("offline", off);
  window.addEventListener("online", on);
  window.addEventListener("pageshow", onVisible);
  document.addEventListener("visibilitychange", onVisible);
  void poll();

  monitorStop = () => {
    alive = false;
    if (timer !== null) clearTimeout(timer);
    window.removeEventListener("offline", off);
    window.removeEventListener("online", on);
    window.removeEventListener("pageshow", onVisible);
    document.removeEventListener("visibilitychange", onVisible);
    monitorStop = null;
  };
  return monitorStop;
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
 * - On final failure the machine goes "offline" and the real
 *   error is thrown; the caller turns it into friendly English.
 * - On success one sample to the machine (slow if over 4s);
 *   the machine's hysteresis decides what actually shows.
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
      reportReconnecting();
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
        reportFailure(true);
      } else if (r.status < 500) {
        reportSuccess(Date.now() - started, FETCH_SLOW_MS);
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
  reportFailure(true);
  throw lastError;
}
