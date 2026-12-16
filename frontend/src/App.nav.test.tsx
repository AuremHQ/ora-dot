import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import App from "./App";
import { installHealthyFetch } from "./test/mockFetch";

// Sidebar v3 chunk 2b: nav shrink, Browser entry, moved sections,
// and the Undo-window pin.

type Json = Record<string, unknown>;
function install(extra: Record<string, Json> = {}) {
  installHealthyFetch();
  const base = globalThis.fetch;
  const calls: { path: string; method: string }[] = [];
  globalThis.fetch = (async (input: string | URL | Request, init?: RequestInit) => {
    const raw = typeof input === "string" ? input : input instanceof URL ? input.pathname : input.url;
    const path = raw.split("?")[0];
    calls.push({ path, method: (init?.method ?? "GET").toUpperCase() });
    if (extra[path]) {
      return { ok: true, status: 200, clone() { return this; }, json: async () => extra[path] } as Response;
    }
    return base(input, init);
  }) as typeof fetch;
  return calls;
}

beforeEach(() => {
  Object.defineProperty(window, "innerWidth", { value: 1280, configurable: true });
});
afterEach(() => cleanup());

const navNames = () =>
  Array.from(document.querySelectorAll(".side nav button, .side .side-foot button")).map(
    (b) => b.getAttribute("aria-label"),
  );

describe("App nav shrink (chunk 2b)", () => {
  it("shows the five-entry nav with no active runs", async () => {
    install();
    render(<App />);
    await screen.findByText("ORA Dot");
    expect(navNames()).toEqual(["Chat", "Drop Inbox", "Approvals", "Settings"]);
  });

  it("Browser entry appears from the active-runs endpoint, with the count", async () => {
    install({
      "/api/browser-agent/active": {
        count: 2,
        runs: [
          { id: 7, status: "running", conversation_id: null },
          { id: 6, status: "awaiting_approval", conversation_id: null },
        ],
      },
    });
    render(<App />);
    const b = await screen.findByLabelText("Browser");
    expect(b.textContent).toContain("2");
  });

  it("an endpoint error keeps the nav without crashing", async () => {
    installHealthyFetch();
    const base = globalThis.fetch;
    globalThis.fetch = (async (input: string | URL | Request, init?: RequestInit) => {
      const raw = typeof input === "string" ? input : input instanceof URL ? input.pathname : input.url;
      if (raw.includes("/api/browser-agent/active")) throw new Error("down");
      return base(input, init);
    }) as typeof fetch;
    render(<App />);
    await screen.findByText("ORA Dot");
    expect(navNames()).toEqual(["Chat", "Drop Inbox", "Approvals", "Settings"]);
  });

  it("the Settings gear opens the hub (moved sections live there)", async () => {
    install();
    render(<App />);
    await screen.findByText("ORA Dot");
    fireEvent.click(screen.getByLabelText("Settings"));
    expect(await screen.findByText("Library")).toBeTruthy();
    expect(screen.getByText("Security")).toBeTruthy();
  });

  it("Ctrl+B still collapses to the rail with the same entries", async () => {
    install();
    render(<App />);
    await screen.findByText("ORA Dot");
    await act(async () => {
      fireEvent.keyDown(window, { key: "b", ctrlKey: true });
    });
    expect(document.querySelector(".side.rail")).not.toBeNull();
    expect(navNames()).toEqual(["Chat", "Drop Inbox", "Approvals", "Settings"]);
  });

  it("Stop (Ctrl+.) with an Undo window showing writes nothing", async () => {
    const until = new Date(Date.now() + 3600_000).toISOString();
    const calls = install({
      "/api/approvals": {
        approvals: [
          {
            id: 1, kind: "change", tool: "write_file", args: {}, what: "Write a.txt",
            why: "", files: [], total_bytes: 0, status: "executed",
            confirmations: 1, confirmations_required: 1, source: "chat",
            run_id: null, conversation_id: null, undo_until: until,
            undoable: true, created_at: new Date().toISOString(), remaining: 3600,
          },
        ],
      },
    });
    render(<App />);
    await screen.findByText("ORA Dot");
    await act(async () => {
      await new Promise((r) => setTimeout(r, 50));
    });
    calls.length = 0;
    await act(async () => {
      fireEvent.keyDown(window, { key: ".", ctrlKey: true });
      await new Promise((r) => setTimeout(r, 50));
    });
    const writes = calls.filter((c) => c.method !== "GET");
    expect(writes).toEqual([]);
  });
});
