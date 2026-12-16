import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import App from "./App";
import { installHealthyFetch } from "./test/mockFetch";

// Sidebar v3 chunk 3: Ctrl+K opens the Memory / Documents / Drop Inbox
// cards in the chat, and a reloaded chat shows them again.

type Json = Record<string, unknown>;
function install(extra: Record<string, Json | ((body: Json) => Json)> = {}) {
  installHealthyFetch();
  const base = globalThis.fetch;
  const calls: { path: string; method: string; body: Json }[] = [];
  globalThis.fetch = (async (input: string | URL | Request, init?: RequestInit) => {
    const raw = typeof input === "string" ? input : input instanceof URL ? input.pathname : input.url;
    const path = raw.split("?")[0];
    const body = init?.body ? (JSON.parse(String(init.body)) as Json) : {};
    calls.push({ path, method: (init?.method ?? "GET").toUpperCase(), body });
    const hit = extra[path];
    if (hit) {
      const out = typeof hit === "function" ? hit(body) : hit;
      return { ok: true, status: 200, clone() { return this; }, json: async () => out } as Response;
    }
    return base(input, init);
  }) as typeof fetch;
  return calls;
}

beforeEach(() => {
  Object.defineProperty(window, "innerWidth", { value: 1280, configurable: true });
});
afterEach(() => {
  cleanup();
  window.localStorage.removeItem("ora-dot-conversation-id");
});

async function palette(label: RegExp) {
  await act(async () => {
    fireEvent.keyDown(window, { key: "k", ctrlKey: true });
  });
  const box = await screen.findByPlaceholderText(/type a command/i);
  fireEvent.change(box, { target: { value: label.source.replace(/\\/g, "") } });
  fireEvent.click(await screen.findByText(label));
}

describe("App chat cards (chunk 3)", () => {
  it("Ctrl+K has an Open command for each card, and the Go-to ones stay", async () => {
    install();
    render(<App />);
    await screen.findByText("ORA Dot");
    await act(async () => {
      fireEvent.keyDown(window, { key: "k", ctrlKey: true });
    });
    const box = await screen.findByPlaceholderText(/type a command/i);
    for (const t of ["Open Memory card", "Open Documents card", "Open Drop Inbox card", "Go to Memory", "Go to Documents & Links"]) {
      fireEvent.change(box, { target: { value: t } });
      expect(await screen.findByText(t)).toBeTruthy();
    }
  });

  it("running Open Memory card asks the server and shows the card in the chat", async () => {
    const calls = install({
      "/api/cards/open": {
        ok: true,
        conversation_id: "c1",
        message: { id: 9, role: "assistant", content: "Here is your memory.", cards: [{ id: 3, kind: "memory", v: 1, state: {}, stale: false }] },
      },
      "/api/memory": { memory: [] },
    });
    render(<App />);
    await screen.findByText("ORA Dot");
    await palette(/Open Memory card/);
    await waitFor(() => expect(calls.some((c) => c.path === "/api/cards/open" && c.body.kind === "memory")).toBe(true));
    expect(await screen.findByRole("heading", { name: "Memory" })).toBeTruthy();
    expect(await screen.findByText(/nothing remembered yet/i)).toBeTruthy();
  });

  it("a reloaded chat shows its saved cards again", async () => {
    window.localStorage.setItem("ora-dot-conversation-id", "c9");
    install({
      "/api/conversations": { conversations: [{ id: "c9", title: "Memory", updated_at: "2026-12-16T00:00:00Z", message_count: 1 }] },
      "/api/conversations/c9": {
        id: "c9", title: "Memory", read_only: false,
        messages: [{ id: 1, role: "assistant", content: "Your documents.", cards: [{ id: 5, kind: "documents", v: 1, state: { q: "tea" }, stale: false }] }],
      },
      "/api/documents": { documents: [] },
    });
    render(<App />);
    await screen.findByText("ORA Dot");
    // House rule 3: the last conversation is restored on load.
    expect(await screen.findByRole("heading", { name: "Documents" })).toBeTruthy();
  });

  it("a server refusal shows a plain error and no card", async () => {
    install({ "/api/cards/open": { ok: false, error: "unknown card" } });
    render(<App />);
    await screen.findByText("ORA Dot");
    await palette(/Open Memory card/);
    expect(await screen.findByText(/could not open/i)).toBeTruthy();
    expect(screen.queryByRole("heading", { name: "Memory" })).toBeNull();
  });
});
