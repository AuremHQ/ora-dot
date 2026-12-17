// OnlineLight tests (Teji, 2026-12-17) — corner heartbeat light.
// Real /api/health poll hi sach hai: green tabhi jab health ok +
// ollama_available + latency <=1500ms. Slow / ollama down / 1 fail
// = yellow, 2+ lagatar fail = red, wapas ok = green.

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

function light() {
  return screen.getByRole("status");
}

beforeEach(() => {
  vi.useFakeTimers();
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.restoreAllMocks();
});

describe("OnlineLight", () => {
  it("green: health ok, ollama available, fast jawab", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => healthResponse(true)));
    render(<OnlineLight />);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(light().getAttribute("data-state")).toBe("green");
    expect(light().textContent).toContain("Online");
    expect(light().getAttribute("aria-live")).toBe("polite");
    expect(fetch).toHaveBeenCalledWith(
      "/api/health",
      expect.objectContaining({ signal: expect.any(AbortSignal) }),
    );
  });

  it("yellow: jawab slow hai (>1500ms)", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(
        () =>
          new Promise<Response>((resolve) => {
            window.setTimeout(() => resolve(healthResponse(true)), 2000);
          }),
      ),
    );
    render(<OnlineLight />);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2000);
    });
    expect(light().getAttribute("data-state")).toBe("yellow");
    expect(light().textContent).toContain("Slow hai");
  });

  it("yellow: server ok par ollama_available false", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => healthResponse(false)));
    render(<OnlineLight />);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(light().getAttribute("data-state")).toBe("yellow");
    expect(light().textContent).toContain("Slow hai");
  });

  it("1 fail yellow, 2 lagatar fail red, phir recovery green", async () => {
    const fetchMock = vi
      .fn()
      .mockRejectedValueOnce(new Error("network down"))
      .mockRejectedValueOnce(new Error("network down"))
      .mockResolvedValue(healthResponse(true));
    vi.stubGlobal("fetch", fetchMock);
    render(<OnlineLight />);

    // Pehla poll (mount par) fail — yellow, abhi red nahi.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(light().getAttribute("data-state")).toBe("yellow");
    expect(light().textContent).toContain("Slow hai");

    // Dusra poll 5s baad, wo bhi fail — red Offline.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5000);
    });
    expect(light().getAttribute("data-state")).toBe("red");
    expect(light().textContent).toContain("Offline");

    // Teesra poll ok — wapas green Online.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5000);
    });
    expect(light().getAttribute("data-state")).toBe("green");
    expect(light().textContent).toContain("Online");
    expect(fetchMock).toHaveBeenCalledTimes(3);
  });

  it("timeout (3s se zyada latka jawab) fail gina jata hai", async () => {
    // Fetch kabhi resolve nahi hota, par abort signal par reject
    // karta hai — jaise asal browser karta hai.
    vi.stubGlobal(
      "fetch",
      vi.fn(
        (_url: string, init?: RequestInit) =>
          new Promise<Response>((_resolve, reject) => {
            init?.signal?.addEventListener("abort", () =>
              reject(new Error("aborted")),
            );
          }),
      ),
    );
    render(<OnlineLight />);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(3000);
    });
    expect(light().getAttribute("data-state")).toBe("yellow");
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5000);
    });
    expect(light().getAttribute("data-state")).toBe("red");
    expect(light().textContent).toContain("Offline");
  });
});

// Flicker fix (Teji video 2026-12-17): latency threshold ke aas-paas
// ghumne se light har poll par Online/Slow flip hoti thi, label width
// badalne se pill jump karta tha, aur bottom:110 par Generating dock
// ke Stop button se takrata tha.
describe("OnlineLight flicker fix", () => {
  it("ek slow poll se green flip nahi hota (debounce)", async () => {
    let call = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn(() => {
        call += 1;
        if (call === 2) {
          return new Promise<Response>((resolve) => {
            window.setTimeout(
              () => resolve(healthResponse(true)), 2000);
          });
        }
        return Promise.resolve(healthResponse(true));
      }),
    );
    render(<OnlineLight />);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(light().getAttribute("data-state")).toBe("green");
    // Dusra poll slow (2000ms) — akela slow sample flip na kare.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(7000);
    });
    expect(light().getAttribute("data-state")).toBe("green");
  });

  it("pill fixed width + Stop dock se upar (overlap nahi)", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => healthResponse(true)));
    render(<OnlineLight />);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    const el = light() as HTMLElement;
    expect(el.style.width).toBe("96px");
    expect(parseInt(el.style.bottom, 10)).toBeGreaterThanOrEqual(190);
    expect(el.style.pointerEvents).toBe("none");
  });
});
