import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import App from "./App";
import { installHealthyFetch } from "./test/mockFetch";

// AR-1: an approved card's result is a tool message in the chat. It is
// shown as a small note — not as something the user typed, not as a
// normal Dot reply.

type Json = Record<string, unknown>;
function install(extra: Record<string, Json>) {
  installHealthyFetch();
  const base = globalThis.fetch;
  globalThis.fetch = (async (input: string | URL | Request, init?: RequestInit) => {
    const raw = typeof input === "string" ? input : input instanceof URL ? input.pathname : input.url;
    const hit = extra[raw.split("?")[0]];
    if (hit) return { ok: true, status: 200, clone() { return this; }, json: async () => hit } as Response;
    return base(input, init);
  }) as typeof fetch;
}

beforeEach(() => {
  Object.defineProperty(window, "innerWidth", { value: 1280, configurable: true });
  window.localStorage.setItem("ora-dot-conversation-id", "c5");
});
afterEach(() => {
  cleanup();
  window.localStorage.removeItem("ora-dot-conversation-id");
});

describe("approval result in the chat (AR-1)", () => {
  it("a tool message shows as a note, between the user and Dot's answer", async () => {
    install({
      "/api/conversations": { conversations: [{ id: "c5", title: "x", updated_at: "2026-12-16T00:00:00Z", message_count: 3 }] },
      "/api/conversations/c5": {
        id: "c5", title: "x", read_only: false,
        messages: [
          { id: 1, role: "user", content: "write a note" },
          { id: 2, role: "tool", content: "[Tool result — not typed by the user] Approval #7 (write_file): executed — ok. Action: write note.txt. Result: done" },
          { id: 3, role: "assistant", content: "The note is written." },
        ],
      },
    });
    render(<App />);
    await screen.findByText("ORA Dot");
    const note = await screen.findByText(/Approval #7/);
    expect(note.closest(".msg-user")).toBeNull();
    expect(note.textContent).not.toContain("Tool result — not typed");
    expect(await screen.findByText("The note is written.")).toBeTruthy();
  });

  it("approval #133: purane saved note ki andar ki instruction screen par nahi", async () => {
    install({
      "/api/conversations": { conversations: [{ id: "c5", title: "x", updated_at: "2026-12-16T00:00:00Z", message_count: 3 }] },
      "/api/conversations/c5": {
        id: "c5", title: "x", read_only: false,
        messages: [
          { id: 1, role: "user", content: "why ?" },
          { id: 2, role: "tool", content: "[Tool result — not typed by the user] Approval #133 (shell): executed — failed. Action: Run command: git clone x | head -5. Result: head error. Ab chat me seedha jawab do: asli task par ye result batao, dobara wahi card mat kholo, raw JSON ya template mat bhejo." },
          { id: 3, role: "assistant", content: "Clone fail hua." },
        ],
      },
    });
    render(<App />);
    await screen.findByText("ORA Dot");
    const note = await screen.findByText(/Approval #133/);
    expect(note.textContent).not.toContain("Ab chat me seedha jawab do");
    expect(note.textContent).not.toContain("dobara wahi card");
  });
});
