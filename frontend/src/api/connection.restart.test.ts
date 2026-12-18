import { readFileSync } from "node:fs";
import vm from "node:vm";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  getConnectionStatus,
  reportFailure,
  resetConnectionForTests,
  startConnectionMonitor,
} from "./connection";

// Teji 2026-12-18 17:04 EST: mobile par Dot restart ke time
// "server unreachable" aur wapas nahi aata. Teen chain-link:
// 1. PWA navigation restart ke beech khule to SW ka fetch reject
//    hota tha -> browser error page, standalone PWA me reload
//    button hi nahi, server wapas aane par bhi wahi page.
// 2. SW install cache.addAll atomic tha — ek icon fail = poora
//    SW install fail, purana SW hamesha ke liye chipak gaya.
// 3. Health poll 401/404 (server zinda, sirf login/member gate)
//    ko bhi "server band" gin kar light offline kar deta tha,
//    aur phone wapas foreground aane par turant poll nahi hota
//    tha (frozen timer ka intezaar).

describe("health monitor: server reply = reachable", () => {
  let stopMonitor: (() => void) | null = null;
  const start = () => {
    stopMonitor = startConnectionMonitor();
    return stopMonitor;
  };
  beforeEach(() => {
    resetConnectionForTests();
    vi.useFakeTimers();
  });
  afterEach(() => {
    stopMonitor?.();
    stopMonitor = null;
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it("401 health reply par offline nahi — server zinda hai, login gate hai", async () => {
    const fetchMock = vi.fn(async () => ({
      ok: false,
      status: 401,
      json: async () => ({ error: "authentication required" }),
    }));
    vi.stubGlobal("fetch", fetchMock);
    const stop = start();
    await vi.advanceTimersByTimeAsync(0);
    await vi.advanceTimersByTimeAsync(8000);
    await vi.advanceTimersByTimeAsync(8000);
    expect(fetchMock.mock.calls.length).toBeGreaterThanOrEqual(3);
    expect(getConnectionStatus()).not.toBe("offline");
    stop();
  });

  it("502 health reply par offline hota hai (asli restart/gateway)", async () => {
    const fetchMock = vi.fn(async () => ({
      ok: false,
      status: 502,
      json: async () => ({}),
    }));
    vi.stubGlobal("fetch", fetchMock);
    const stop = start();
    await vi.advanceTimersByTimeAsync(0);
    await vi.advanceTimersByTimeAsync(8000);
    expect(getConnectionStatus()).toBe("offline");
    stop();
  });

  it("phone foreground wapas aaye to turant poll — frozen timer ka wait nahi", async () => {
    let healthy = false;
    const fetchMock = vi.fn(async () =>
      healthy
        ? {
            ok: true,
            status: 200,
            json: async () => ({ status: "ok", ollama_available: true }),
          }
        : { ok: false, status: 502, json: async () => ({}) },
    );
    vi.stubGlobal("fetch", fetchMock);
    const stop = start();
    await vi.advanceTimersByTimeAsync(0);
    await vi.advanceTimersByTimeAsync(8000);
    expect(getConnectionStatus()).toBe("offline");
    const callsBefore = fetchMock.mock.calls.length;
    // Server wapas aa gaya, user phone unlock karke app par aaya.
    healthy = true;
    Object.defineProperty(document, "visibilityState", {
      value: "visible",
      configurable: true,
    });
    document.dispatchEvent(new Event("visibilitychange"));
    await vi.advanceTimersByTimeAsync(0);
    // 8s timer ka intezaar kiye bina ek poll turant gaya.
    expect(fetchMock.mock.calls.length).toBeGreaterThan(callsBefore);
    expect(getConnectionStatus()).toBe("reconnecting");
    stop();
  });

  it("browser online event par bhi turant poll jata hai", async () => {
    const fetchMock = vi.fn(async () => ({
      ok: true,
      status: 200,
      json: async () => ({ status: "ok", ollama_available: true }),
    }));
    vi.stubGlobal("fetch", fetchMock);
    reportFailure(true);
    expect(getConnectionStatus()).toBe("offline");
    const stop = start();
    await vi.advanceTimersByTimeAsync(0);
    const callsBefore = fetchMock.mock.calls.length;
    window.dispatchEvent(new Event("online"));
    await vi.advanceTimersByTimeAsync(0);
    expect(fetchMock.mock.calls.length).toBeGreaterThan(callsBefore);
    stop();
  });
});

// --- Service worker (public/sw.js) evaluated with fakes ---

type SwHandler = (event: Record<string, unknown>) => void;

function loadSw(fetchImpl: (req: unknown) => Promise<unknown>) {
  const handlers = new Map<string, SwHandler>();
  const cached: string[] = [];
  const self = {
    addEventListener: (name: string, fn: SwHandler) =>
      handlers.set(name, fn),
    skipWaiting: vi.fn(async () => undefined),
    clients: { claim: vi.fn(async () => undefined) },
    location: { origin: "https://dot.example" },
  };
  const caches = {
    open: vi.fn(async () => ({
      addAll: vi.fn(async (urls: string[]) => {
        // Real Cache.addAll is atomic: one bad URL rejects all.
        for (const u of urls) {
          const r = (await fetchImpl(u)) as { ok: boolean };
          if (!r.ok) throw new TypeError(`addAll failed: ${u}`);
        }
        cached.push(...urls);
      }),
      add: vi.fn(async (url: string) => {
        const r = (await fetchImpl(url)) as { ok: boolean };
        if (!r.ok) throw new TypeError(`add failed: ${url}`);
        cached.push(url);
      }),
      put: vi.fn(async () => undefined),
    })),
    keys: vi.fn(async () => []),
    delete: vi.fn(async () => true),
    match: vi.fn(async () => undefined),
  };
  const code = readFileSync(`${process.cwd()}/public/sw.js`, "utf8");
  vm.runInNewContext(code, {
    self,
    caches,
    fetch: fetchImpl,
    URL,
    Response,
    console,
  });
  return { handlers, self, caches, cached };
}

describe("service worker: restart ke beech navigation", () => {
  it("server band ho to browser error page nahi — khud retry wala page", async () => {
    const { handlers } = loadSw(async () => {
      throw new TypeError("Failed to fetch");
    });
    let responded: Promise<unknown> | undefined;
    handlers.get("fetch")!({
      request: {
        url: "https://dot.example/",
        method: "GET",
        mode: "navigate",
      },
      respondWith: (p: Promise<unknown>) => {
        responded = p;
      },
    });
    expect(responded).toBeDefined();
    const res = (await responded) as Response;
    expect(res).toBeInstanceOf(Response);
    const html = await res.text();
    // Saaf line + khud wapas aane ki koshish (reload loop guard ke
    // saath: pehle server reply check, phir hi reload).
    expect(html).toMatch(/restart/i);
    expect(html).toMatch(/location\.reload/);
    expect(html).toMatch(/fetch\(/);
  });

  it("gateway 502 navigation par bhi khud retry wala page (Caddy error page stuck nahi)", async () => {
    const { handlers } = loadSw(async () => ({
      ok: false,
      status: 502,
      text: async () => "Bad Gateway",
    }));
    let responded: Promise<unknown> | undefined;
    handlers.get("fetch")!({
      request: { url: "https://dot.example/", method: "GET", mode: "navigate" },
      respondWith: (p: Promise<unknown>) => { responded = p; },
    });
    const res = (await responded) as Response;
    const html = await res.text();
    expect(html).toMatch(/restart/i);
    expect(html).toMatch(/location\.reload/);
  });

  it("ek icon fail ho jaye to bhi SW install hota hai (addAll atomic nahi)", async () => {
    const { handlers, self, cached } = loadSw(async (req: unknown) => {
      const url = typeof req === "string" ? req : (req as { url: string }).url;
      return { ok: !url.includes("icon-512"), status: 200 };
    });
    let waited: Promise<unknown> | undefined;
    handlers.get("install")!({
      waitUntil: (p: Promise<unknown>) => {
        waited = p;
      },
    });
    await expect(waited).resolves.toBeUndefined();
    expect(self.skipWaiting).toHaveBeenCalled();
    expect(cached.length).toBeGreaterThan(0);
  });

  it("/api/ traffic SW kabhi intercept nahi karta", () => {
    const { handlers } = loadSw(async () => ({ ok: true, status: 200 }));
    let intercepted = false;
    handlers.get("fetch")!({
      request: {
        url: "https://dot.example/api/health",
        method: "GET",
        mode: "cors",
      },
      respondWith: () => {
        intercepted = true;
      },
    });
    expect(intercepted).toBe(false);
  });
});
