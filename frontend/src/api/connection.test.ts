import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api, friendlyError } from "./client";
import {
  getConnectionStatus,
  resetConnectionForTests,
} from "./connection";

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });

describe("phone link retry / offline (Lane C)", () => {
  beforeEach(() => {
    resetConnectionForTests();
    vi.useFakeTimers();
  });
  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it("GET 502,502 phir 200 — khud retry karke theek ho jata hai", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(json({}, 502))
      .mockResolvedValueOnce(json({}, 503))
      .mockResolvedValueOnce(json({ ok: true, model: "m", ollama_available: true }));
    vi.stubGlobal("fetch", fetchMock);
    const p = api.health();
    await vi.runAllTimersAsync();
    await expect(p).resolves.toMatchObject({ ok: true });
    expect(fetchMock).toHaveBeenCalledTimes(3);
    expect(getConnectionStatus()).toBe("online");
  });

  it("GET baar-baar fail — raw TypeError nahi, saaf Hinglish offline", async () => {
    const fetchMock = vi.fn().mockRejectedValue(new TypeError("Failed to fetch"));
    vi.stubGlobal("fetch", fetchMock);
    const p = api.health();
    const assertion = expect(p).rejects.toThrow(/Could not reach the Dot server/);
    await vi.runAllTimersAsync();
    await assertion;
    expect(fetchMock.mock.calls.length).toBeGreaterThan(1);
    expect(getConnectionStatus()).toBe("offline");
  });

  it("POST kabhi auto-retry nahi — duplicate message nahi banta", async () => {
    const fetchMock = vi.fn().mockRejectedValue(new TypeError("Failed to fetch"));
    vi.stubGlobal("fetch", fetchMock);
    const p = api.chatStart("hello");
    const assertion = expect(p).rejects.toThrow(/Could not reach the Dot server/);
    await vi.runAllTimersAsync();
    await assertion;
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("double-tap ek hi POST — dusra tap wahi jawab, dusri request nahi", async () => {
    let resolveFetch: (r: Response) => void = () => {};
    const fetchMock = vi.fn(
      () => new Promise<Response>((res) => { resolveFetch = res; }),
    );
    vi.stubGlobal("fetch", fetchMock);
    const a = api.chatStart("hello");
    const b = api.chatStart("hello");
    expect(fetchMock).toHaveBeenCalledTimes(1);
    resolveFetch(json({ run_id: "r1", conversation_id: "c1", stage: "queued" }));
    await expect(a).resolves.toMatchObject({ run_id: "r1" });
    await expect(b).resolves.toMatchObject({ run_id: "r1" });
    // Sequential (pehla khatam) dobara bhejna allowed hai.
    const fetch2 = vi.fn().mockResolvedValue(
      json({ run_id: "r2", conversation_id: "c1", stage: "queued" }),
    );
    vi.stubGlobal("fetch", fetch2);
    await expect(api.chatStart("hello")).resolves.toMatchObject({ run_id: "r2" });
    expect(fetch2).toHaveBeenCalledTimes(1);
  });

  it("502 final — HTTP code nahi, PC band/update wali saaf line", async () => {
    const fetchMock = vi.fn().mockResolvedValue(json({}, 502));
    vi.stubGlobal("fetch", fetchMock);
    const p = api.health();
    const assertion = expect(p).rejects.toThrow(/PC is off or Dot is updating\/restarting/);
    await vi.runAllTimersAsync();
    await assertion;
    expect(getConnectionStatus()).toBe("offline");
  });

  it("friendlyError raw cheezein chhupata hai, server ki saaf wajah rakhta hai", () => {
    expect(friendlyError(new TypeError("Failed to fetch"))).toMatch(/Could not reach the Dot server/);
    expect(friendlyError(new Error("HTTP 503 on /api/health"))).toMatch(/PC is off/);
    expect(friendlyError(new Error("HTTP 500 on /api/health: boom stack"))).not.toMatch(/boom|HTTP/);
    expect(
      friendlyError(new Error("HTTP 403 on /api/x: Windows Hello check needed")),
    ).toBe("Windows Hello check needed");
    expect(friendlyError("weird")).not.toMatch(/weird/);
  });
});
