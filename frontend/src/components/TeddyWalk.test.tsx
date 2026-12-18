import { act, cleanup, render, screen } from "@testing-library/react";
import { readFileSync } from "node:fs";
import { afterEach, describe, expect, it, vi } from "vitest";
import TeddyWalk, { stageFloor } from "./TeddyWalk";

// Teji 2026-12-18 01:10 (preview approved): asal healthy bear,
// transparent, Generating dock me dheere asal chal se left->right.
// Neeche line/dots/labels NAHI. Nakli % nahi — asal stage floor.
// Done par bear end par ruke (still) + phoolon ki baarish;
// fail/cancel par phool nahi.

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.restoreAllMocks();
});

function bear() {
  return screen.getByTestId("teddy-walk-bear") as HTMLImageElement;
}
function pos() {
  return Number(bear().dataset.pos);
}

describe("TeddyWalk (asal bear, Teji 2026-12-18)", () => {
  it("asal bear asset hai — icon/emoji nahi, transparent webp embed", () => {
    render(<TeddyWalk stage="generating" />);
    expect(bear().src.startsWith("data:image/webp;base64,")).toBe(true);
    expect(bear().src).not.toContain("icon-192");
    expect(bear().alt).toBe("");
  });

  it("neeche line, dots, labels kuch nahi", () => {
    const { container } = render(<TeddyWalk stage="generating" />);
    expect(container.querySelector(".teddy-track-line")).toBeNull();
    expect(container.querySelector(".teddy-dot")).toBeNull();
    expect(container.textContent).not.toMatch(/Queued|Soch raha|%/);
  });

  it("stage floor asal stage par hai, nakli % nahi", () => {
    expect(stageFloor("queued")).toBeLessThan(stageFloor("reading"));
    expect(stageFloor("reading")).toBeLessThan(stageFloor("generating"));
    expect(stageFloor("generating")).toBeLessThan(stageFloor("verifying"));
    expect(stageFloor("verifying")).toBeLessThan(92);
    render(<TeddyWalk stage="queued" />);
    expect(pos()).toBe(stageFloor("queued"));
  });

  it("stage aane par bear dheere aage badhta hai, jump nahi, peeche nahi", () => {
    vi.useFakeTimers();
    const { rerender } = render(<TeddyWalk stage="generating" />);
    const before = pos();
    const sizeBefore = Number(bear().dataset.size);
    rerender(<TeddyWalk stage="verifying" />);
    // Stage aate hi ekdum aage/bada NAHI (Teji 01:15).
    expect(pos()).toBe(before);
    expect(Number(bear().dataset.size)).toBe(sizeBefore);
    act(() => {
      vi.advanceTimersByTime(2000);
    });
    // 2 second me sirf asal chal jitna aage, size bhi thoda hi bada.
    expect(pos()).toBeGreaterThan(before);
    expect(pos() - before).toBeLessThanOrEqual(8);
    expect(Number(bear().dataset.size) - sizeBefore).toBeLessThanOrEqual(10);
    act(() => {
      vi.advanceTimersByTime(30000);
    });
    expect(pos()).toBeGreaterThanOrEqual(stageFloor("verifying"));
    rerender(<TeddyWalk stage="reading" />);
    expect(pos()).toBeGreaterThanOrEqual(stageFloor("verifying"));
  });

  it("lambi task me dheere creep karta hai, end se pehle nahi pahunchta", () => {
    vi.useFakeTimers();
    render(<TeddyWalk stage="generating" />);
    const start = pos();
    act(() => {
      vi.advanceTimersByTime(10000);
    });
    expect(pos()).toBeGreaterThan(start);
    // Teji 01:28: aur slow — ~1%/second, 10 second me ~10 hi aage.
    expect(pos() - start).toBeGreaterThanOrEqual(8);
    expect(pos() - start).toBeLessThanOrEqual(12);
    act(() => {
      vi.advanceTimersByTime(120000);
    });
    // Done se pehle end (92) par kabhi nahi.
    expect(pos()).toBeLessThan(92);
  });

  it("done par bear end par rukta hai (still) aur phool barste hain", () => {
    render(<TeddyWalk stage="done" done />);
    expect(pos()).toBe(92);
    expect(bear().dataset.still).toBe("true");
    const shower = screen.getByTestId("flower-shower");
    expect(shower.textContent).toMatch(/🌸|🌼|🌺/);
  });

  it("start size Generating text jitna chhota, end par ~3 guna bada (Teji 01:14)", () => {
    vi.useFakeTimers();
    const { rerender } = render(<TeddyWalk stage="queued" />);
    const startSize = Number(bear().dataset.size);
    expect(startSize).toBeGreaterThan(0);
    expect(startSize).toBeLessThanOrEqual(44);
    rerender(<TeddyWalk stage="generating" />);
    // Stage aate hi size jump nahi — dheere badhta hai (01:15).
    expect(Number(bear().dataset.size)).toBe(startSize);
    act(() => {
      vi.advanceTimersByTime(8000);
    });
    const midSize = Number(bear().dataset.size);
    expect(midSize).toBeGreaterThan(startSize);
    rerender(<TeddyWalk stage="done" done />);
    const endSize = Number(bear().dataset.size);
    expect(endSize / startSize).toBeGreaterThanOrEqual(2.7);
    expect(endSize / startSize).toBeLessThanOrEqual(3.3);
  });

  it("fail/cancel par phool nahi barste", () => {
    const { rerender } = render(<TeddyWalk stage="error" />);
    expect(screen.queryByTestId("flower-shower")).toBeNull();
    rerender(<TeddyWalk stage="cancelled" />);
    expect(screen.queryByTestId("flower-shower")).toBeNull();
  });

  it("reduced-motion par still image, creep band", () => {
    window.matchMedia = ((q: string) => ({
      matches: q.includes("reduced-motion"),
      media: q,
      addEventListener: () => {},
      removeEventListener: () => {},
    })) as unknown as typeof window.matchMedia;
    vi.useFakeTimers();
    render(<TeddyWalk stage="generating" />);
    expect(bear().dataset.still).toBe("true");
    const start = pos();
    act(() => {
      vi.advanceTimersByTime(10000);
    });
    expect(pos()).toBe(start);
    const css = readFileSync("src/styles.css", "utf8");
    const reduced =
      css
        .match(/@media\s*\(prefers-reduced-motion:\s*reduce\)\s*\{([\s\S]*?)\n\}/g)
        ?.join("\n") ?? "";
    expect(reduced).toMatch(/\.teddy-walk-bear\s*\{[^}]*transition:\s*none/);
    expect(reduced).toMatch(/\.teddy-petal\s*\{[^}]*animation:\s*none/);
  });
});
