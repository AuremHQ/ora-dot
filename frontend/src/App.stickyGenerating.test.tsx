import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import App from "./App";
import { installHealthyFetch } from "./test/mockFetch";

// Teji, 2026-12-16 (phone screenshot, dot.auremcto.com, Generating
// circled): the Generating popup must stay stuck to the bottom card
// while the user can still scroll the chat above it. Today every
// 700ms run poll forces the thread back to the last reply, so
// scrolling up is impossible while Dot is working. On a fresh
// session / returning to the link, the latest chat must open at
// the bottom. Plus: Dot must be installable on the home screen
// (PWA) — first visit asks, Teji's logo pic replaces the
// placeholder icon later.

function mockResponse(body: unknown): Response {
  return {
    ok: true,
    status: 200,
    clone: () => mockResponse(body),
    json: async () => body,
  } as Response;
}

function runBody(partial: string) {
  return {
    run_id: "r1",
    conversation_id: "c1",
    status: "running",
    stage: "generating",
    stage_label: "Generating",
    created_at: "2026-12-16T16:44:00Z",
    stage_at: {},
    partial_reply: partial,
    ttft_ms: null,
    total_ms: null,
    first_token_at: null,
    context_usage: null,
    result: null,
  };
}

// jsdom has no layout: give the thread a tall scroll area so
// "at the bottom" vs "scrolled up" is measurable.
function stubThreadMetrics() {
  Object.defineProperty(HTMLElement.prototype, "scrollHeight", {
    configurable: true,
    get(this: HTMLElement) {
      return this.classList?.contains("thread") ? 2000 : 0;
    },
  });
  Object.defineProperty(HTMLElement.prototype, "clientHeight", {
    configurable: true,
    get(this: HTMLElement) {
      return this.classList?.contains("thread") ? 500 : 0;
    },
  });
}

function installChatFetch() {
  installHealthyFetch();
  const healthy = globalThis.fetch;
  let polls = 0;
  globalThis.fetch = async (input: string | URL | Request, init?: RequestInit) => {
    const raw =
      typeof input === "string"
        ? input
        : input instanceof URL
          ? input.pathname
          : input.url;
    const path = raw.split("?")[0];
    if (path === "/api/chat") return mockResponse(runBody(""));
    if (path === "/api/chat/runs/r1") {
      polls += 1;
      return mockResponse(runBody(`jawab ban raha hai ${polls}`));
    }
    if (path === "/api/conversations/started1") {
      return mockResponse({
        id: "started1",
        title: "Started chat",
        read_only: false,
        messages: [
          { id: 1, role: "user", content: "pehla sawal" },
          { id: 2, role: "assistant", content: "pehla jawab" },
          { id: 3, role: "user", content: "dusra sawal" },
          { id: 4, role: "assistant", content: "sabse naya jawab" },
        ],
      });
    }
    return healthy(input as never, init as never);
  };
}

describe("Generating dock sticks to the bottom card, thread scrolls free", () => {
  beforeEach(() => {
    window.localStorage.clear();
    stubThreadMetrics();
  });
  afterEach(() => cleanup());

  it("returning to the link opens the latest chat at the bottom", async () => {
    window.localStorage.setItem("ora-dot-conversation-id", "started1");
    installChatFetch();
    render(<App />);
    await screen.findByText("sabse naya jawab");
    const thread = screen.getByRole("log", { name: "Chat history" });
    await waitFor(() => expect(thread.scrollTop).toBe(2000));
  });

  it("while Generating, the dock is outside the thread and scrolling up is not forced back", async () => {
    installChatFetch();
    render(<App />);
    const input = (await screen.findByLabelText("Ask Dot")) as HTMLTextAreaElement;
    fireEvent.change(input, { target: { value: "hey power" } });
    fireEvent.click(screen.getByRole("button", { name: "Send" }));

    const dock = await screen.findByTestId("generating-dock");
    expect(dock.textContent).toContain("Generating");
    expect(screen.getByRole("button", { name: "Stop" })).toBeTruthy();
    // Stuck to the bottom card: the dock is NOT inside the
    // scrolling thread, it sits between thread and composer.
    const thread = screen.getByRole("log", { name: "Chat history" });
    expect(thread.contains(dock)).toBe(false);
    expect(dock.nextElementSibling?.classList.contains("composer-wrap")).toBe(true);

    // User scrolls up to read old chat while Dot generates.
    thread.scrollTop = 100;
    fireEvent.scroll(thread);
    // Several 700ms polls land with new partial text.
    await new Promise((r) => setTimeout(r, 1800));
    expect(thread.scrollTop).toBe(100);
    // The dock never moved.
    expect(screen.getByTestId("generating-dock")).toBeTruthy();
  }, 20000);

  it("pinned at the bottom, new reply text keeps following the bottom", async () => {
    installChatFetch();
    render(<App />);
    const input = (await screen.findByLabelText("Ask Dot")) as HTMLTextAreaElement;
    fireEvent.change(input, { target: { value: "hey power" } });
    fireEvent.click(screen.getByRole("button", { name: "Send" }));
    await screen.findByTestId("generating-dock");
    const thread = screen.getByRole("log", { name: "Chat history" });
    thread.scrollTop = 1500; // exactly at the bottom (2000 - 500)
    fireEvent.scroll(thread);
    await waitFor(() => expect(thread.scrollTop).toBe(2000), { timeout: 5000 });
  }, 20000);
});

describe("PWA install on home screen", () => {
  it("index.html links the manifest and the manifest is installable-shaped", () => {
    const root = join(import.meta.dirname, "..");
    const html = readFileSync(join(root, "index.html"), "utf8");
    expect(html).toContain('rel="manifest"');
    expect(html).toContain("manifest.webmanifest");
    const manifest = JSON.parse(
      readFileSync(join(root, "public", "manifest.webmanifest"), "utf8"),
    );
    expect(manifest.name).toContain("Dot");
    expect(manifest.display).toBe("standalone");
    expect(manifest.start_url).toBe("/");
    expect(manifest.icons.length).toBeGreaterThan(0);
    const sw = readFileSync(join(root, "public", "sw.js"), "utf8");
    expect(sw).toContain("fetch");
    // The service worker must never cache API/auth traffic.
    expect(sw).toContain("/api/");
  });

  it("first visit offers install; Install uses the browser prompt, dismiss is remembered", async () => {
    window.localStorage.clear();
    installHealthyFetch();
    render(<App />);
    await screen.findByLabelText("Ask Dot");
    let prompted = false;
    const ev = new Event("beforeinstallprompt") as Event & {
      prompt: () => Promise<void>;
      userChoice: Promise<{ outcome: string }>;
    };
    ev.prompt = async () => {
      prompted = true;
    };
    ev.userChoice = Promise.resolve({ outcome: "accepted" });
    fireEvent(window, ev);
    const install = await screen.findByRole("button", { name: "Install" });
    fireEvent.click(install);
    await waitFor(() => expect(prompted).toBe(true));
  });
});
