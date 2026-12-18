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

  it("the 3 step bars are gone from the dock", async () => {
    const dock = await startRun();
    expect(dock.querySelector(".bar")).toBeNull();
  });

  it("Stop emoji button exists; the old text button does not", async () => {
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

  it("bear neeche input line par, stop status row me (Teji 2026-12-18 17:02)", async () => {
    const dock = await startRun();
    const teddy = dock.querySelector('[data-testid="teddy-walk-bear"]');
    expect(teddy).toBeTruthy();
    const label = Array.from(dock.querySelectorAll("b")).find(
      (b) => b.textContent === "Generating",
    );
    expect(label).toBeTruthy();
    // Bear status ke NEECHE hai — dock ki aakhri row, chat input
    // card ke upar wali line par (Teji 2026-12-18 17:02).
    const top = dock.querySelector(".generating-top")!;
    expect(top).toBeTruthy();
    expect(top.contains(teddy)).toBe(true);
    const head = dock.querySelector(".generating-head")!;
    expect(
      head.compareDocumentPosition(top) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
    // Stop emoji status row me, Generating label ke saath.
    const stop = screen.getByRole("button", { name: "Stop" });
    expect(head.contains(stop)).toBe(true);
    expect(
      stop.compareDocumentPosition(teddy!) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
    // Dock seedha composer ke upar — bear composer ki top line par.
    expect(dock.nextElementSibling?.classList.contains("composer-wrap")).toBe(true);
    const thread = screen.getByRole("log", { name: "Chat history" });
    expect(thread.querySelector('[data-testid="teddy-walk-bear"]')).toBeNull();
  });

  it("the real bear walks in the dock; no line/dots; small stop (Teji 2026-12-18)", async () => {
    const dock = await startRun();
    const bear = dock.querySelector(
      '[data-testid="teddy-walk-bear"]',
    ) as HTMLImageElement;
    expect(bear).toBeTruthy();
    // Asal bear asset embed hai, purana icon nahi.
    expect(bear.src.startsWith("data:image/webp;base64,")).toBe(true);
    expect(dock.querySelector('img[src="/icon-192.png"]')).toBeNull();
    // Neeche line/dots/labels nahi.
    expect(dock.querySelector(".teddy-track-line")).toBeNull();
    expect(dock.querySelector(".teddy-dot")).toBeNull();
    const stop = screen.getByRole("button", { name: "Stop" });
    expect(dock.contains(stop)).toBe(true);
    // Teji 17:02: bear neeche wali line (.generating-top) par,
    // Generating text upar apni line par.
    const top = dock.querySelector(".generating-top")!;
    const walk = top.querySelector(".teddy-walk")!;
    expect(walk).toBeTruthy();
    const head = dock.querySelector(".generating-head")!;
    expect(head.querySelector(".teddy-walk")).toBeNull();
    const cssTop = readFileSync("src/styles.css", "utf8");
    expect(cssTop).toMatch(/\.generating-top\s*\{[^}]*align-items:\s*flex-end/);
    const css = readFileSync("src/styles.css", "utf8");
    // Bear dheere chalta hai: left transition linear, jump nahi.
    expect(css).toMatch(
      /\.teddy-walk-bear\s*\{[^}]*transition:\s*left\s+[\d.]+s\s+linear/,
    );
    // Purana dance wala chhota icon gaya.
    expect(css).not.toMatch(/@keyframes\s+teddy-dance/);
    const stopCss = css.match(/\n\.stop\s*\{([^}]*)\}/)?.[1] ?? "";
    const minW = Number(stopCss.match(/min-width:\s*(\d+)px/)?.[1] ?? 999);
    expect(minW).toBeLessThan(44);
    expect(minW).toBeGreaterThanOrEqual(26);
    expect(stopCss).not.toMatch(/animation/);
    // Reduced motion par bear transition + phool band.
    const reduced =
      css
        .match(/@media\s*\(prefers-reduced-motion:\s*reduce\)\s*\{([\s\S]*?)\n\}/g)
        ?.join("\n") ?? "";
    expect(reduced).toMatch(/\.teddy-walk-bear\s*\{[^}]*transition:\s*none/);
  });

  it("the top-left corner teddy is gone, Chat title unchanged", async () => {
    render(<App />);
    await screen.findByLabelText("Ask Dot");
    const header = document.querySelector("header.top");
    expect(header).toBeTruthy();
    expect(header!.querySelector("h1")?.textContent).toBe("Chat");
    expect(header!.querySelector("img.header-logo")).toBeNull();
    expect(header!.querySelector('img[src="/icon-192.png"]')).toBeNull();
  });
});
