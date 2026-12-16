import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import App from "./App";
import { installHealthyFetch } from "./test/mockFetch";

// CV-6: Cancel on a credential card in the real App posts to the
// server, shows Dot's follow-up in the chat, and a reload keeps it.

type Json = Record<string, unknown>;
function install(extra: Record<string, Json | ((body: Json) => Json)>) {
  installHealthyFetch();
  const base = globalThis.fetch;
  const calls: { path: string; body: Json }[] = [];
  globalThis.fetch = (async (input: string | URL | Request, init?: RequestInit) => {
    const raw = typeof input === "string" ? input : input instanceof URL ? input.pathname : input.url;
    const path = raw.split("?")[0];
    const body = init?.body ? (JSON.parse(String(init.body)) as Json) : {};
    calls.push({ path, body });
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

describe("App credential cancel (CV-6)", () => {
  it("Cancel posts the service and card, then Dot's question shows in the chat", async () => {
    window.localStorage.setItem("ora-dot-conversation-id", "c7");
    const calls = install({
      "/api/conversations": { conversations: [{ id: "c7", title: "Token", updated_at: "2026-12-16T00:00:00Z", message_count: 1 }] },
      "/api/conversations/c7": {
        id: "c7", title: "Token", read_only: false,
        messages: [{ id: 1, role: "assistant", content: "I need a token.", cards: [{ id: 11, kind: "credential", v: 1, state: { service: "github", kind: "pat" }, stale: false }] }],
      },
      "/api/credentials/cancel": {
        ok: true, cancels: 1, skipped: false,
        message: { id: 2, role: "assistant", content: "github ka token nahi diya — bina token ke jaari rakhun ya wait karun?" },
      },
    });
    render(<App />);
    await screen.findByText("ORA Dot");
    fireEvent.click(await screen.findByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(calls.some((c) => c.path === "/api/credentials/cancel")).toBe(true));
    const sent = calls.find((c) => c.path === "/api/credentials/cancel")!;
    expect(sent.body).toEqual({ conversation_id: "c7", service: "github", card_id: 11 });
    expect(await screen.findByText(/bina token ke jaari rakhun ya wait karun/)).toBeTruthy();
    expect(await screen.findByText(/Cancelled\. Dot is asking/i)).toBeTruthy();
  });

  it("a reloaded skipped card shows Skipped and no Cancel button", async () => {
    window.localStorage.setItem("ora-dot-conversation-id", "c8");
    install({
      "/api/conversations": { conversations: [{ id: "c8", title: "Token", updated_at: "2026-12-16T00:00:00Z", message_count: 2 }] },
      "/api/conversations/c8": {
        id: "c8", title: "Token", read_only: false,
        messages: [{ id: 1, role: "assistant", content: "I need a token.", cards: [{ id: 12, kind: "credential", v: 1, state: { service: "github", kind: "pat", cancelled: 2, skipped: true }, stale: false }] }],
      },
    });
    render(<App />);
    await screen.findByText("ORA Dot");
    expect(await screen.findByText(/Skipped — token missing/i)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Cancel" })).toBeNull();
    await act(async () => undefined);
  });
});
