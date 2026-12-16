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
    for (const t of ["Open Memory card", "Open Documents card", "Open Drop Inbox card", "Add a token or key", "Go to Memory", "Go to Documents & Links"]) {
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

  it("Add a token or key opens the credential card in the chat", async () => {
    const calls = install({
      "/api/cards/open": {
        ok: true,
        conversation_id: "c2",
        message: { id: 4, role: "assistant", content: "Add a token", cards: [{ id: 8, kind: "credential", v: 1, state: {}, stale: false }] },
      },
    });
    render(<App />);
    await screen.findByText("ORA Dot");
    await palette(/Add a token or key/);
    await waitFor(() => expect(calls.some((c) => c.path === "/api/cards/open" && c.body.kind === "credential")).toBe(true));
    expect(await screen.findByLabelText("Credential card")).toBeTruthy();
    expect((screen.getByLabelText(/token or key/i) as HTMLInputElement).type).toBe("password");
  });

  it("a reloaded chat shows the credential card Dot asked for, and a saved one stays saved", async () => {
    window.localStorage.setItem("ora-dot-conversation-id", "c7");
    install({
      "/api/conversations": { conversations: [{ id: "c7", title: "GitHub", updated_at: "2026-12-16T00:00:00Z", message_count: 1 }] },
      "/api/conversations/c7": {
        id: "c7", title: "GitHub", read_only: false,
        messages: [{ id: 1, role: "assistant", content: "I need a token.", cards: [{ id: 6, kind: "credential", v: 1, state: { service: "github", kind: "pat", reason: "read repos", saved: true }, stale: false }] }],
      },
    });
    render(<App />);
    await screen.findByText("ORA Dot");
    expect(await screen.findByText(/saved in your vault as github/i)).toBeTruthy();
    expect(screen.queryByLabelText(/token or key/i)).toBeNull();
  });

  it("saving from the card tells the server the card is saved, never the value", async () => {
    window.localStorage.setItem("ora-dot-conversation-id", "c7");
    const calls = install({
      "/api/conversations": { conversations: [{ id: "c7", title: "GitHub", updated_at: "2026-12-16T00:00:00Z", message_count: 1 }] },
      "/api/conversations/c7": {
        id: "c7", title: "GitHub", read_only: false,
        messages: [{ id: 1, role: "assistant", content: "I need a token.", cards: [{ id: 6, kind: "credential", v: 1, state: { service: "github", kind: "pat" }, stale: false }] }],
      },
      "/api/vault/card-credential": { ok: true, account: {} },
      "/api/conversations/c7/cards/6/state": { ok: true },
    });
    render(<App />);
    await screen.findByText("ORA Dot");
    const box = await screen.findByLabelText(/token or key/i);
    fireEvent.change(box, { target: { value: "github_pat_SECRETVALUE123" } });
    fireEvent.click(screen.getByRole("button", { name: /save/i }));
    await waitFor(() => expect(calls.some((c) => c.path === "/api/conversations/c7/cards/6/state")).toBe(true));
    const patch = calls.find((c) => c.path === "/api/conversations/c7/cards/6/state")!;
    expect(patch.body).toEqual({ patch: { saved: true } });
    const all = JSON.stringify(calls.filter((c) => c.path !== "/api/vault/card-credential"));
    expect(all).not.toContain("SECRETVALUE");
  });
});
