import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import App from "./App";
import { installHealthyFetch } from "./test/mockFetch";

// Sidebar v3 chunk 4: Ctrl+K opens the Notes / Secrets / Triggers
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

const openReply = (kind: string, line: string) => ({
  ok: true,
  conversation_id: "c4",
  message: { id: 9, role: "assistant", content: line, cards: [{ id: 3, kind, v: 1, state: {}, stale: false }] },
});

describe("App chat cards (chunk 4)", () => {
  it("Ctrl+K has an Open command for Notes, Secrets and Triggers", async () => {
    install();
    render(<App />);
    await screen.findByText("ORA Dot");
    await act(async () => {
      fireEvent.keyDown(window, { key: "k", ctrlKey: true });
    });
    const box = await screen.findByPlaceholderText(/type a command/i);
    for (const t of ["Open Notes card", "Open Secrets card", "Open Triggers card", "Open Memory card", "Go to Memory"]) {
      fireEvent.change(box, { target: { value: t } });
      expect(await screen.findByText(t)).toBeTruthy();
    }
  });

  it("Open Notes card asks the server and shows the card", async () => {
    const calls = install({
      "/api/cards/open": openReply("notes", "Your notes."),
      "/api/notes": { notes: [] },
    });
    render(<App />);
    await screen.findByText("ORA Dot");
    await palette(/Open Notes card/);
    await waitFor(() => expect(calls.some((c) => c.path === "/api/cards/open" && c.body.kind === "notes")).toBe(true));
    expect(await screen.findByRole("heading", { name: "Notes" })).toBeTruthy();
    expect(await screen.findByText(/no notes yet/i)).toBeTruthy();
  });

  it("Open Secrets card shows names only, and Add a token opens the credential card", async () => {
    const calls = install({
      "/api/cards/open": (b) => openReply(b.kind === "credential" ? "credential" : "vault", "line"),
      "/api/vault/names": { names: [{ service: "github.com", name: "org-pat" }], services: [] },
    });
    render(<App />);
    await screen.findByText("ORA Dot");
    await palette(/Open Secrets card/);
    expect(await screen.findByText("github.com")).toBeTruthy();
    expect(screen.getByText("org-pat")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /add a token or key/i }));
    await waitFor(() => expect(calls.some((c) => c.path === "/api/cards/open" && c.body.kind === "credential")).toBe(true));
  });

  it("Open Triggers card shows the list with Pause", async () => {
    install({
      "/api/cards/open": openReply("triggers", "Your triggers."),
      "/api/tasks": {
        tasks: [{ id: 1, name: "Morning digest", enabled: true, trigger_kind: "schedule", next_run_at: null }],
      },
    });
    render(<App />);
    await screen.findByText("ORA Dot");
    await palette(/Open Triggers card/);
    expect(await screen.findByText("Morning digest")).toBeTruthy();
    expect(screen.getByRole("button", { name: /^pause$/i })).toBeTruthy();
  });

  it("a reloaded chat shows its saved Notes card with its search word", async () => {
    window.localStorage.setItem("ora-dot-conversation-id", "c9");
    const calls = install({
      "/api/conversations": { conversations: [{ id: "c9", title: "Notes", updated_at: "2026-12-16T00:00:00Z", message_count: 1 }] },
      "/api/conversations/c9": {
        id: "c9", title: "Notes", read_only: false,
        messages: [{ id: 1, role: "assistant", content: "Your notes.", cards: [{ id: 5, kind: "notes", v: 1, state: { q: "milk" }, stale: false }] }],
      },
      "/api/notes": { notes: [] },
    });
    render(<App />);
    await screen.findByText("ORA Dot");
    expect(await screen.findByRole("heading", { name: "Notes" })).toBeTruthy();
    await waitFor(() => expect(calls.some((c) => c.path === "/api/notes")).toBe(true));
    expect((screen.getByLabelText(/search notes/i) as HTMLInputElement).value).toBe("milk");
  });
});
