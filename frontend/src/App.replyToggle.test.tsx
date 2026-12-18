import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { readFileSync } from "node:fs";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import App from "./App";
import { installHealthyFetch } from "./test/mockFetch";

// Teji, 2026-12-17 23:07 + 23:08 (screenshot, red marks):
// 1. Input/output dono ke message toggles thode SMALL, aur icon row
//    ki shuruaat message text ki starting line se match kare.
// 2. Output ke end wala branch toggle REMOVE, uski jagah Reply
//    toggle — fully wired: click -> ek line ka quote box input ke
//    upar (alag box) -> send par quote reference backend tak ->
//    agent context. Cancel, quote badalna, send ke baad clear,
//    bina quote normal flow — sab test.

type Json = Record<string, unknown>;

const FIRST =
  "This first line should show in the quote\n" +
  "The second line must never appear in the quote box\n" +
  "Neither must the third line.";
const SECOND = "The second answer is different\nits second line is different too.";

function runBody() {
  return {
    run_id: "r1",
    conversation_id: "c9",
    status: "running",
    stage: "generating",
    stage_label: "Generating",
    created_at: "2026-12-17T23:07:00Z",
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
          { id: "c9", title: "Quote", updated_at: "2026-12-17T00:00:00Z", message_count: 3 },
        ],
      });
    if (path === "/api/conversations/c9")
      return reply({
        id: "c9",
        title: "Quote",
        read_only: false,
        messages: [
          { id: 1, role: "user", content: "sawal" },
          { id: 2, role: "assistant", content: FIRST },
          { id: 3, role: "assistant", content: SECOND },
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
  await screen.findByText(/This first line/);
  return calls;
}

beforeEach(() => {
  Object.defineProperty(window, "innerWidth", { value: 1280, configurable: true });
});
afterEach(() => {
  cleanup();
  window.localStorage.removeItem("ora-dot-conversation-id");
});

describe("message toggles small + left aligned (Teji 23:07)", () => {
  it("CSS: icon button under 30px, no double-indent on the assistant row", () => {
    const css = readFileSync("src/styles.css", "utf8");
    const btn = css.match(/\.msg-action-btn\s*\{([^}]*)\}/)?.[1] ?? "";
    const width = Number(btn.match(/width:\s*(\d+)px/)?.[1] ?? 999);
    expect(width).toBeLessThan(30);
    expect(width).toBeGreaterThanOrEqual(24);
    const svg = css.match(/\.msg-action-btn svg\s*\{([^}]*)\}/)?.[1] ?? "";
    expect(Number(svg.match(/width:\s*(\d+)px/)?.[1] ?? 999)).toBeLessThan(16);
    // .answer pehle se padding-left:40px rakhta hai; uske andar
    // .msg-actions ka apna 40px icons ko text se right khiskata tha.
    expect(css).toMatch(/\.answer \.msg-actions\s*\{[^}]*padding-left:\s*0/);
  });
});

describe("reply toggle fully wired (Teji 23:07 + 23:08)", () => {
  it("no branch toggle at the output end, Reply toggle instead", async () => {
    await renderChat();
    // Branch/fork toggle kahin nahi (Teji 2026-12-18 17:02 —
    // user message wala bhi gaya, uski jagah Retry hai).
    expect(screen.queryByRole("button", { name: "Branch from here" })).toBeNull();
    expect(screen.getByRole("button", { name: "Retry" })).toBeTruthy();
    expect(screen.getAllByRole("button", { name: "Reply" })).toHaveLength(2);
  });

  it("click -> one-line quote box, send -> reply_to to backend, then clear", async () => {
    const calls = await renderChat();
    fireEvent.click(screen.getAllByRole("button", { name: "Reply" })[0]);
    const box = await screen.findByTestId("reply-quote");
    expect(box.textContent).toContain("This first line should show in the quote");
    expect(box.textContent).not.toContain("The second line must never");
    expect(box.textContent).not.toContain("third line");
    // Poora output input chip me nahi gaya.
    const input = screen.getByLabelText("Ask Dot") as HTMLTextAreaElement;
    expect(input.value).toBe("");
    fireEvent.change(input, { target: { value: "is line ka matlab?" } });
    fireEvent.click(screen.getByRole("button", { name: "Send" }));
    await waitFor(() =>
      expect(calls.some((c) => c.path === "/api/chat")).toBe(true),
    );
    const sent = calls.find((c) => c.path === "/api/chat")!;
    expect(sent.body.message).toBe("is line ka matlab?");
    expect(sent.body.reply_to).toMatchObject({ message_id: 2 });
    expect(String((sent.body.reply_to as Json).snippet)).toContain("This first line");
    // Bhejne ke baad quote box clear.
    await waitFor(() =>
      expect(screen.queryByTestId("reply-quote")).toBeNull(),
    );
  });

  it("quote can be cancelled and swapped to another response", async () => {
    await renderChat();
    fireEvent.click(screen.getAllByRole("button", { name: "Reply" })[0]);
    expect((await screen.findByTestId("reply-quote")).textContent).toContain("This first line");
    fireEvent.click(screen.getAllByRole("button", { name: "Reply" })[1]);
    const box = await screen.findByTestId("reply-quote");
    expect(box.textContent).toContain("The second answer is different");
    expect(box.textContent).not.toContain("This first line");
    fireEvent.click(screen.getByRole("button", { name: "Cancel reply" }));
    await waitFor(() => expect(screen.queryByTestId("reply-quote")).toBeNull());
  });

  it("normal send without a quote: no reply_to is sent", async () => {
    const calls = await renderChat();
    const input = screen.getByLabelText("Ask Dot") as HTMLTextAreaElement;
    fireEvent.change(input, { target: { value: "normal sawal" } });
    fireEvent.click(screen.getByRole("button", { name: "Send" }));
    await waitFor(() =>
      expect(calls.some((c) => c.path === "/api/chat")).toBe(true),
    );
    const sent = calls.find((c) => c.path === "/api/chat")!;
    expect(sent.body.message).toBe("normal sawal");
    expect(sent.body.reply_to ?? null).toBeNull();
  });
});
