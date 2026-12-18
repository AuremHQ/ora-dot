import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { readFileSync } from "node:fs";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import App from "./App";
import { installHealthyFetch } from "./test/mockFetch";

// Teji, 2026-12-17 22:44 (screenshot, red crosses + green box):
// 1. Generating ke neeche wali 3 step bars (Queued / Reading
//    documents / Generating) REMOVE. Bottom token-usage bar alag
//    hai — use nahi chhedna.
// 2. Right side wala "Stop" text button REMOVE; stop emoji button
//    "Generating" wording ke bilkul right, same line par.
// 4. Top-left corner wala teddy ("Chat" title ke left) REMOVE;
//    Generating wala teddy rehna hai.
// 3. Teddy (reply-robo) neeche — Generating wording ke bilkul
//    upar, dock ke andar; thread me door akela nahi.

function mockResponse(body: unknown): Response {
  return {
    ok: true,
    status: 200,
    clone: () => mockResponse(body),
    json: async () => body,
  } as Response;
}

function runBody() {
  return {
    run_id: "r1",
    conversation_id: "c1",
    status: "running",
    stage: "generating",
    stage_label: "Generating",
    created_at: "2026-12-17T22:44:00Z",
    stage_at: {},
    partial_reply: "",
    ttft_ms: null,
    total_ms: null,
    first_token_at: null,
    context_usage: null,
    result: null,
  };
}

describe("Generating dock UI (Teji 2026-12-17 22:44)", () => {
  let stopCalls: string[] = [];

  beforeEach(() => {
    window.localStorage.clear();
    stopCalls = [];
    installHealthyFetch();
    const healthy = globalThis.fetch;
    globalThis.fetch = async (input: string | URL | Request, init?: RequestInit) => {
      const raw =
        typeof input === "string"
          ? input
          : input instanceof URL
            ? input.pathname
            : input.url;
      const path = raw.split("?")[0];
      if (path === "/api/chat") return mockResponse(runBody());
      if (path === "/api/chat/runs/r1/stop") {
        stopCalls.push(path);
        return mockResponse({ ok: true });
      }
      if (path === "/api/chat/runs/r1") return mockResponse(runBody());
      return healthy(input as never, init as never);
    };
  });
  afterEach(() => cleanup());

  async function startRun() {
    render(<App />);
    const input = (await screen.findByLabelText("Ask Dot")) as HTMLTextAreaElement;
    fireEvent.change(input, { target: { value: "go" } });
    fireEvent.click(screen.getByRole("button", { name: "Send" }));
    return screen.findByTestId("generating-dock");
  }

  it("3 step bars gayab hain dock se", async () => {
    const dock = await startRun();
    expect(dock.querySelector(".bar")).toBeNull();
  });

  it("Stop emoji button hai; purana text button nahi", async () => {
    const dock = await startRun();
    const stop = screen.getByRole("button", { name: "Stop" });
    // Emoji wala button, "Stop" text wala nahi.
    expect(stop.textContent).toContain("🛑");
    expect(stop.textContent?.trim()).not.toBe("Stop");
    expect(stop.getAttribute("aria-label")).toBe("Stop");
    expect(dock.contains(stop)).toBe(true);
    // Click wahi stop function chalata hai.
    fireEvent.click(stop);
    await waitFor(() => expect(stopCalls).toEqual(["/api/chat/runs/r1/stop"]));
  });

  it("teddy dock me Generating ke bilkul upar hai, thread me nahi", async () => {
    const dock = await startRun();
    const teddy = dock.querySelector('[data-testid="reply-robo"]');
    expect(teddy).toBeTruthy();
    const label = Array.from(dock.querySelectorAll("b")).find(
      (b) => b.textContent === "Generating",
    );
    expect(label).toBeTruthy();
    // Teddy Generating se pehle (upar) aata hai.
    expect(
      teddy!.compareDocumentPosition(label!) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
    const thread = screen.getByRole("log", { name: "Chat history" });
    expect(thread.querySelector('[data-testid="reply-robo"]')).toBeNull();
  });

  it("teddy green line par chipka, stop chhota aur teddy-top se neeche (Teji 23:13)", async () => {
    const dock = await startRun();
    const teddy = dock.querySelector('[data-testid="reply-robo"]')!;
    const stop = screen.getByRole("button", { name: "Stop" });
    const label = Array.from(dock.querySelectorAll("b")).find(
      (b) => b.textContent === "Generating",
    )!;
    // Teddy aur stop ek hi top row me, Generating uske neeche:
    // dono ka bottom green line (Generating ke bilkul upar) par.
    const top = teddy.parentElement!;
    expect(top.className).toContain("generating-top");
    expect(top.contains(stop)).toBe(true);
    expect(
      top.compareDocumentPosition(label) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
    const css = readFileSync("src/styles.css", "utf8");
    // Bottom align: stop green line se upar, teddy ke top se neeche
    // (stop teddy se chhota hai, isliye uska top neeche rehta hai).
    expect(css).toMatch(/\.generating-top\s*\{[^}]*align-items:\s*flex-end/);
    // Teddy aur Generating ke beech gap lagbhag khatm.
    expect(css).toMatch(/\.generating-teddy\s*\{[^}]*margin-bottom:\s*0/);
    const stopCss = css.match(/\.stop\s*\{([^}]*)\}/)?.[1] ?? "";
    const minW = Number(stopCss.match(/min-width:\s*(\d+)px/)?.[1] ?? 999);
    expect(minW).toBeLessThan(44);
    expect(minW).toBeGreaterThanOrEqual(26);
    expect(Number(stopCss.match(/font-size:\s*(\d+)px/)?.[1] ?? 999)).toBeLessThanOrEqual(16);
  });

  it("teddy dance karta hai generating me; stop static (Teji 2026-12-18)", async () => {
    const dock = await startRun();
    const teddy = dock.querySelector('[data-testid="reply-robo"]')!;
    expect(teddy.className).toContain("generating-teddy");
    const css = readFileSync("src/styles.css", "utf8");
    // Dance keyframes: bounce + sway, pair line par tike rahen
    // (transform-origin bottom center).
    expect(css).toMatch(/@keyframes\s+teddy-dance\s*\{/);
    const frames = css.match(/@keyframes\s+teddy-dance\s*\{([\s\S]*?)\n\}/)?.[1] ?? "";
    expect(frames).toMatch(/translateY\(/);
    expect(frames).toMatch(/rotate\(/);
    const teddyCss = css.match(/\.generating-teddy\s*\{([^}]*)\}/)?.[1] ?? "";
    expect(teddyCss).toMatch(/animation:\s*teddy-dance\s+[\d.]+s[^;]*infinite/);
    expect(teddyCss).toMatch(/transform-origin:\s*bottom\s+center/);
    // Stop tap target hilna nahi chahiye.
    const stopCss = css.match(/\.stop\s*\{([^}]*)\}/)?.[1] ?? "";
    expect(stopCss).not.toMatch(/animation/);
    // Reduced motion par dance band.
    const reduced = css.match(
      /@media\s*\(prefers-reduced-motion:\s*reduce\)\s*\{([\s\S]*?)\n\}/g,
    )?.join("\n") ?? "";
    expect(reduced).toMatch(/\.generating-teddy\s*\{[^}]*animation:\s*none/);
  });

  it("top-left corner wala teddy gaya, Chat title waisa hi hai", async () => {
    render(<App />);
    await screen.findByLabelText("Ask Dot");
    const header = document.querySelector("header.top");
    expect(header).toBeTruthy();
    expect(header!.querySelector("h1")?.textContent).toBe("Chat");
    expect(header!.querySelector("img.header-logo")).toBeNull();
    expect(header!.querySelector('img[src="/icon-192.png"]')).toBeNull();
  });
});
