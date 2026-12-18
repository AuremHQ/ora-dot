// OnlineLight tests (Teji, 2026-12-17) — corner heartbeat light.
// Real /api/health poll hi sach hai: green tabhi jab health ok +
// ollama_available + latency <=2500ms. Slow / ollama down / 2
// lagatar fail = yellow, 3+ lagatar fail = red. 1 akela fail
// state nahi badalta (Helsinki VPS + Tailscale DERP relay chain
// ki latency aam taur par 600-1800ms hai, kabhi 3s se upar bhi —
// purane 1500ms slow / 3000ms timeout / 1-fail-yellow par light
// green/yellow/red flap hoti thi jabki server down nahi tha).
// Red/yellow se wapas green ke liye 2 lagatar ok poll chahiye.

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

  it("yellow: jawab slow hai (>2500ms)", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(
        () =>
          new Promise<Response>((resolve) => {
            window.setTimeout(() => resolve(healthResponse(true)), 3000);
          }),
      ),
    );
    render(<OnlineLight />);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(3000);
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

  it("1 fail state rakhta hai, 2 fail yellow, 3 fail red, recovery 2 ok se green", async () => {
    const fetchMock = vi
      .fn()
      .mockRejectedValueOnce(new Error("network down"))
      .mockRejectedValueOnce(new Error("network down"))
      .mockRejectedValueOnce(new Error("network down"))
      .mockResolvedValue(healthResponse(true));
    vi.stubGlobal("fetch", fetchMock);
    render(<OnlineLight />);

    // Pehla poll (mount par) fail — shuru wali yellow hi rehti
    // hai, 1 fail par koi flip nahi.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(light().getAttribute("data-state")).toBe("yellow");
    expect(light().textContent).toContain("Slow hai");

    // Dusra poll 5s baad, wo bhi fail — yellow, abhi red nahi
    // (purana code yahin red kar deta tha).
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5000);
    });
    expect(light().getAttribute("data-state")).toBe("yellow");
    expect(light().textContent).toContain("Slow hai");

    // Teesra lagatar fail — ab red Offline.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5000);
    });
    expect(light().getAttribute("data-state")).toBe("red");
    expect(light().textContent).toContain("Offline");

    // Ek ok poll — abhi red hi, recovery debounce hai (purana
    // code red se ek ok par turant green kar deta tha).
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5000);
    });
    expect(light().getAttribute("data-state")).toBe("red");
    expect(light().textContent).toContain("Offline");

    // Dusra lagatar ok poll — wapas green Online.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5000);
    });
    expect(light().getAttribute("data-state")).toBe("green");
    expect(light().textContent).toContain("Online");
    expect(fetchMock).toHaveBeenCalledTimes(5);
  });

  it("green par 1 fail flip nahi karta, 2 fail yellow, recovery 2 ok se green", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(healthResponse(true))
      .mockRejectedValueOnce(new Error("relay hiccup"))
      .mockRejectedValueOnce(new Error("relay hiccup"))
      .mockResolvedValue(healthResponse(true));
    vi.stubGlobal("fetch", fetchMock);
    render(<OnlineLight />);

    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(light().getAttribute("data-state")).toBe("green");

    // 1 fail — green hi rehta hai (purana code yahin yellow
    // kar deta tha, yahi flap ki jad thi).
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5000);
    });
    expect(light().getAttribute("data-state")).toBe("green");
    expect(light().textContent).toContain("Online");

    // 2 lagatar fail — yellow, red nahi.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5000);
    });
    expect(light().getAttribute("data-state")).toBe("yellow");
    expect(light().textContent).toContain("Slow hai");

    // 1 ok — abhi yellow.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5000);
    });
    expect(light().getAttribute("data-state")).toBe("yellow");

    // 2 lagatar ok — green.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5000);
    });
    expect(light().getAttribute("data-state")).toBe("green");
    expect(light().textContent).toContain("Online");
  });

  it("2000ms latency green hai (slow threshold 2500ms, purana 1500 nahi)", async () => {
    // DERP relay chain par 2000ms aam hai — use slow kehna hi
    // flap tha.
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
    expect(light().getAttribute("data-state")).toBe("green");
    expect(light().textContent).toContain("Online");
  });

  it("timeout 8s hai (3s nahi) aur latke jawab fail gine jate hain", async () => {
    // Fetch kabhi resolve nahi hota, par abort signal par reject
    // karta hai — jaise asal browser karta hai. Chain kabhi 3s
    // se upar leti hai, is liye timeout 8s hai.
    const signals: AbortSignal[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(
        (_url: string, init?: RequestInit) =>
          new Promise<Response>((_resolve, reject) => {
            if (init?.signal) signals.push(init.signal);
            init?.signal?.addEventListener("abort", () =>
              reject(new Error("aborted")),
            );
          }),
      ),
    );
    render(<OnlineLight />);
    // 3s par purana code abort kar deta tha — naya nahi karta.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(3000);
    });
    expect(signals[0].aborted).toBe(false);
    // 8s par pehla poll abort = 1 fail — state (yellow) wahi.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5000);
    });
    expect(signals[0].aborted).toBe(true);
    expect(light().getAttribute("data-state")).toBe("yellow");
    // Dusra poll (5s par shuru, 13s par abort) = 2 fail — yellow,
    // abhi red nahi.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5000);
    });
    expect(light().getAttribute("data-state")).toBe("yellow");
    // Teesra poll (10s par shuru, 18s par abort) = 3 fail — red.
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
              () => resolve(healthResponse(true)), 3000);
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
    // Dusra poll slow (3000ms > 2500ms) — akela slow sample
    // flip na kare.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(8000);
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
