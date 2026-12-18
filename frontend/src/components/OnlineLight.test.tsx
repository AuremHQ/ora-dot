// OnlineLight tests — light only (Teji 2026-12-18 13:46).
// No Online/Offline text and no corner pill: just the 10px light
// next to the Chat title. The state machine itself (hysteresis,
// slow/offline samples) is covered by api/connection.test.ts and
// ConnectionFluctuation.test.tsx; here only the display contract.

import { act, cleanup, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import OnlineLight from "./OnlineLight";

function healthResponse(ollamaAvailable = true) {
  return {
    ok: true,
    status: 200,
    json: async () => ({
      status: "ok",
      model: "qwen3:8b",
      ollama_available: ollamaAvailable,
      ollama_url: "http://127.0.0.1:11434",
      audit_events: 0,
    }),
  } as Response;
}

beforeEach(() => {
  vi.useFakeTimers();
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.restoreAllMocks();
});

describe("OnlineLight (light only)", () => {
  it("online: green light, no text, words only in aria-label/title", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => healthResponse(true)));
    render(<OnlineLight />);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    const light = screen.getByRole("status");
    expect(light.getAttribute("data-state")).toBe("online");
    expect(light.textContent?.trim()).toBe("");
    expect(light.getAttribute("aria-label")).toBe("Connection: Online");
    expect(light.getAttribute("title")).toContain("Online");
    const el = light as HTMLElement;
    expect(el.style.width).toBe("10px");
    expect(el.style.height).toBe("10px");
    expect(el.style.position).not.toBe("fixed");
  });

  it("ollama down: light is not green and still shows no text", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => healthResponse(false)));
    render(<OnlineLight />);
    // Hysteresis: slow needs 2 samples in a row (8s poll).
    await act(async () => {
      await vi.advanceTimersByTimeAsync(8000);
    });
    const light = screen.getByRole("status");
    expect(light.getAttribute("data-state")).not.toBe("online");
    expect(light.textContent?.trim()).toBe("");
    expect(light.getAttribute("aria-label")).toMatch(/^Connection: /);
  });
});
