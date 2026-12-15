import { act, cleanup, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import App from "./App";
import { installHealthyFetch } from "./test/mockFetch";

// Audit 2026-12-14: the 3-second refresh loop (audit, approvals, tasks,
// drafts, triggers, inbox, desktop, hello) kept firing in a hidden tab.
// A hidden tab has nobody to show the result to, so it should pause,
// and catch up at once when the tab becomes visible again.

function setVisibility(state: "visible" | "hidden") {
  Object.defineProperty(document, "visibilityState", { value: state, configurable: true });
  Object.defineProperty(document, "hidden", { value: state === "hidden", configurable: true });
}

function auditCalls(fetchMock: ReturnType<typeof vi.fn>) {
  return fetchMock.mock.calls.filter((c) => String(c[0]).includes("/api/audit")).length;
}

describe("3s refresh loop vs hidden tab", () => {
  beforeEach(() => {
    Object.defineProperty(window, "innerWidth", { value: 1280, configurable: true });
    vi.useFakeTimers({ shouldAdvanceTime: true });
    setVisibility("visible");
  });
  afterEach(() => {
    cleanup();
    setVisibility("visible");
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  async function mount() {
    installHealthyFetch();
    const spy = vi.spyOn(globalThis, "fetch");
    render(<App />);
    await screen.findByText("ORA Dot");
    return spy as unknown as ReturnType<typeof vi.fn>;
  }

  it("keeps refreshing while the tab is visible (control)", async () => {
    const f = await mount();
    const before = auditCalls(f);
    await act(async () => { await vi.advanceTimersByTimeAsync(9000); });
    expect(auditCalls(f)).toBeGreaterThan(before);
  });

  it("does not refresh while the tab is hidden", async () => {
    const f = await mount();
    setVisibility("hidden");
    await act(async () => { await vi.advanceTimersByTimeAsync(100); });
    const before = auditCalls(f);
    await act(async () => { await vi.advanceTimersByTimeAsync(30000); });
    expect(auditCalls(f)).toBe(before);
  });

  it("refreshes right away when the tab becomes visible again", async () => {
    const f = await mount();
    setVisibility("hidden");
    await act(async () => { await vi.advanceTimersByTimeAsync(10000); });
    const before = auditCalls(f);
    setVisibility("visible");
    await act(async () => {
      document.dispatchEvent(new Event("visibilitychange"));
      await vi.advanceTimersByTimeAsync(50);
    });
    expect(auditCalls(f)).toBeGreaterThan(before);
  });
});
