import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { readFileSync } from "node:fs";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import App from "./App";
import { installHealthyFetch } from "./test/mockFetch";

// Teji, 2026-12-18 17:02 (screenshot, red marks):
// 1. Bear neeche move karo — chat input card ke upar wali line
//    par chale (dock ki sabse neeche wali row, composer ki top
//    border line bear ke pairon ke neeche).
// 2. User ke task/message par Retry toggle add karo (pehle kaha
//    tha, abhi nahi hai) — click par wahi message dobara chale,
//    duplicate user bubble nahi.
// 3. Upar wala branch/fork toggle REMOVE (pehle kaha tha, nahi
//    hua) — user message par bhi nahi rehna.

type Json = Record<string, unknown>;

function runBody() {
  return {
    run_id: "r1",
    conversation_id: "c9",
    status: "running",
    stage: "generating",
    stage_label: "Generating",
    created_at: "2026-12-18T17:02:00Z",
    stage_at: {},
    partial_reply: "",
    ttft_ms: null,
    total_ms: null,
    first_token_at: null,
    context_usage: null,
    result: null,
  };
}

function install() {
  installHealthyFetch();
  const base = globalThis.fetch;
  const calls: { path: string; body: Json }[] = [];
  globalThis.fetch = (async (input: string | URL | Request, init?: RequestInit) => {
    const raw =
      typeof input === "string" ? input : input instanceof URL ? input.pathname : input.url;
    const path = raw.split("?")[0];
    const body = init?.body ? (JSON.parse(String(init.body)) as Json) : {};
    calls.push({ path, body });
    const reply = (out: unknown) =>
      ({ ok: true, status: 200, clone() { return this; }, json: async () => out }) as Response;
    if (path === "/api/conversations")
      return reply({
        conversations: [
          { id: "c9", title: "Retry", updated_at: "2026-12-18T00:00:00Z", message_count: 2 },
        ],
      });
    if (path === "/api/conversations/c9")
      return reply({
        id: "c9",
        title: "Retry",
        read_only: false,
        messages: [
          { id: 1, role: "user", content: "Kithna fast hai ye model" },
          { id: 2, role: "assistant", content: "Jawab" },
        ],
      });
    if (path === "/api/chat") return reply(runBody());
    if (path.startsWith("/api/chat/runs/")) return reply(runBody());
    return base(input, init);
  }) as typeof fetch;
  return calls;
}

async function renderChat() {
  window.localStorage.setItem("ora-dot-conversation-id", "c9");
  const calls = install();
  render(<App />);
  await screen.findByText("Kithna fast hai ye model");
  return calls;
}

beforeEach(() => {
  Object.defineProperty(window, "innerWidth", { value: 390, configurable: true });
});
afterEach(() => {
  cleanup();
  window.localStorage.removeItem("ora-dot-conversation-id");
});

describe("bear down + user retry + no fork (Teji 2026-12-18 17:02)", () => {
  it("fork/branch toggle gone everywhere, Retry on the user message", async () => {
    await renderChat();
    expect(screen.queryByRole("button", { name: "Branch from here" })).toBeNull();
    const retry = screen.getByRole("button", { name: "Retry" });
    expect(retry).toBeTruthy();
    // Retry user message wali action row me hai (copy/edit ke saath).
    const row = retry.closest(".msg-actions")!;
    expect(row.querySelector('[aria-label="Copy"]')).toBeTruthy();
    expect(row.querySelector('[aria-label="Edit"]')).toBeTruthy();
  });

  it("Retry click resends the same user message, no duplicate bubble", async () => {
    const calls = await renderChat();
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(calls.some((c) => c.path === "/api/chat")).toBe(true));
    const sent = calls.find((c) => c.path === "/api/chat")!;
    expect(sent.body.message).toBe("Kithna fast hai ye model");
    expect(screen.getAllByText("Kithna fast hai ye model")).toHaveLength(1);
  });

  it("bear walks on the line above the chat input card", async () => {
    await renderChat();
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    const dock = await screen.findByTestId("generating-dock");
    const bear = dock.querySelector('[data-testid="teddy-walk-bear"]')!;
    expect(bear).toBeTruthy();
    // Bear status text ke NEECHE hai — dock ki aakhri row.
    const head = dock.querySelector(".generating-head")!;
    expect(
      head.compareDocumentPosition(bear) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
    // Dock seedha composer-wrap ke upar hai, beech me kuch nahi —
    // composer ki top border hi woh line hai jis par bear chalta hai.
    const composerWrap = document.querySelector(".composer-wrap")!;
    expect(dock.nextElementSibling).toBe(composerWrap);
    const css = readFileSync("src/styles.css", "utf8");
    // Dock ke neeche padding nahi — bear ke pair line par.
    expect(css).toMatch(/\.running-dock-inner\s*\{[^}]*padding:\s*8px 0 0/);
    expect(css).toMatch(/\.composer-wrap\s*\{[^}]*border-top:\s*1px solid var\(--line\)/);
    // Bear track dock ke bottom par chipka hai.
    expect(css).toMatch(/\.teddy-walk\s*\{[^}]*margin-bottom:\s*0/);
  });
});
