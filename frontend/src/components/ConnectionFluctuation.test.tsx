import { act, cleanup, render } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  getConnectionStatus,
  reportFailure,
  reportReconnecting,
  reportSuccess,
  resetConnectionForTests,
} from "../api/connection";
import OnlineLight from "./OnlineLight";

// Teji video + screenshot 2026-12-18 11:19, order 11:21 "sbb kuch
// fix kro batter way se": ek hi state machine, ek hi status pill,
// hysteresis dono taraf, flicker impossible, layout shift zero.

beforeEach(() => {
  resetConnectionForTests();
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("connection state machine (one source of truth)", () => {
  it("online -> slow needs 2 slow samples in a row", () => {
    reportSuccess(3000);
    expect(getConnectionStatus()).toBe("online");
    reportSuccess(3000);
    expect(getConnectionStatus()).toBe("slow");
  });

  it("alternating slow/fast samples never flicker to slow", () => {
    for (let i = 0; i < 10; i++) {
      reportSuccess(3000);
      reportSuccess(500);
      expect(getConnectionStatus()).toBe("online");
    }
  });

  it("slow -> online needs 2 fast samples in a row", () => {
    reportSuccess(3000);
    reportSuccess(3000);
    expect(getConnectionStatus()).toBe("slow");
    reportSuccess(500);
    expect(getConnectionStatus()).toBe("slow");
    // Beech me slow sample — streak tuta, pill wahi ruke.
    reportSuccess(3000);
    reportSuccess(500);
    expect(getConnectionStatus()).toBe("slow");
    reportSuccess(500);
    expect(getConnectionStatus()).toBe("online");
  });

  it("full flow online -> slow -> offline -> reconnecting -> online", () => {
    reportSuccess(3000);
    reportSuccess(3000);
    expect(getConnectionStatus()).toBe("slow");
    // Health fail: pehla fail state nahi badalta, dusra offline.
    reportFailure(false);
    expect(getConnectionStatus()).toBe("slow");
    reportFailure(false);
    expect(getConnectionStatus()).toBe("offline");
    // Wapas: pehla success reconnecting, dusra online — flap nahi.
    reportSuccess(500);
    expect(getConnectionStatus()).toBe("reconnecting");
    reportSuccess(500);
    expect(getConnectionStatus()).toBe("online");
  });

  it("hard failure (gateway/final) is offline at once", () => {
    reportFailure(true);
    expect(getConnectionStatus()).toBe("offline");
  });

  it("reconnecting signal never disturbs online/slow", () => {
    reportReconnecting();
    expect(getConnectionStatus()).toBe("online");
    reportSuccess(3000);
    reportSuccess(3000);
    reportReconnecting();
    expect(getConnectionStatus()).toBe("slow");
  });

  it("rapid mixed samples keep the displayed state stable", () => {
    const seen: string[] = [];
    const samples = [3000, 400, 3200, 600, 2900, 300, 3100, 500];
    for (const ms of samples) {
      reportSuccess(ms);
      seen.push(getConnectionStatus());
    }
    expect(new Set(seen)).toEqual(new Set(["online"]));
  });
});

describe("single status light (layout shift zero)", () => {
  it("light only: fixed 10px dot, no text, no fixed pill (Teji 2026-12-18 13:46)", () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => ({
        ok: true,
        json: async () => ({ status: "ok", ollama_available: true }),
      })),
    );
    const { container } = render(<OnlineLight />);
    const pill = container.querySelector(
      "[data-connection-status]",
    ) as HTMLElement;
    expect(pill).not.toBeNull();
    expect(pill.className).not.toContain("approval");
    expect(pill.style.position).not.toBe("fixed");
    expect(pill.style.width).toBe("10px");
    expect(pill.style.height).toBe("10px");
    expect(pill.textContent?.trim()).toBe("");
    expect(pill.getAttribute("aria-label")).toMatch(/^Connection: /);
  });

  it("status change does not change light size or position", () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => ({
        ok: true,
        json: async () => ({ status: "ok", ollama_available: true }),
      })),
    );
    const { container } = render(<OnlineLight />);
    const pill = container.querySelector(
      "[data-connection-status]",
    ) as HTMLElement;
    const before = {
      width: pill.style.width,
      right: pill.style.right,
      bottom: pill.style.bottom,
    };
    act(() => reportFailure(true));
    expect(pill.textContent?.trim()).toBe("");
    expect(pill.getAttribute("aria-label")).toBe("Connection: Offline");
    expect(pill.style.width).toBe(before.width);
    expect(pill.style.right).toBe(before.right);
    expect(pill.style.bottom).toBe(before.bottom);
  });
});
