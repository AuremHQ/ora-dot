import { act, cleanup, render, screen } from "@testing-library/react";
import { readFileSync } from "node:fs";
import { afterEach, describe, expect, it, vi } from "vitest";
import { bannerWhat, displayApprovalWhat } from "./components/ApprovalCard";
import TeddyWalk from "./components/TeddyWalk";
import type { Approval } from "./api/client";

// Teji 2026-12-18 18:20 (screenshot): do issues.
// 1. Top par green "Successfully done — Run command: ..." banner
//    poori screen jitna lamba/wide aata hai. Chhota karo: chat
//    column jitni width, center, lambi command short summary me
//    truncate — poori detail card ke andar rahe.
// 2. Bear mobile par sahi hai, desktop par slow karo: desktop par
//    bina kuch hue bear 50% tak aa jata hai (creep zyada tez).
//    Mobile speed waisi hi, desktop breakpoint se slow.

const LONG_WHAT =
  "Run command: cd C:\\Users\\tejis && git clone " +
  "https://github.com/AuremHQ/ora-dot.git ora-dot-fix && cd ora-dot-fix && " +
  "npm --prefix frontend install && npm --prefix frontend test 2>&1 | tail -20\n" +
  "1) cd C:\\Users\\tejis\n2) git clone (up to 120s)";

function approval(what: string): Approval {
  return { what, tool: "run_command" } as unknown as Approval;
}

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.restoreAllMocks();
});

describe("success banner chhota (Teji 2026-12-18 18:20)", () => {
  it("lambi command banner me short summary hai, detail card ke liye poori rehti hai", () => {
    const short = bannerWhat(approval(LONG_WHAT));
    expect(short).not.toContain("\n");
    expect(short).not.toContain("1) cd");
    expect(short.length).toBeLessThanOrEqual(72);
    expect(short.endsWith("...")).toBe(true);
    // Detail gayab nahi: card wala full text waisa hi.
    expect(displayApprovalWhat(approval(LONG_WHAT))).toBe(LONG_WHAT);
  });

  it("App success/denied banner full what nahi, bannerWhat use karta hai", () => {
    const app = readFileSync("src/App.tsx", "utf8");
    expect(app).not.toMatch(
      /showSuccess\(`✓ Successfully done — \$\{displayApprovalWhat/,
    );
    expect(app).not.toMatch(
      /showSuccess\(`Denied — \$\{displayApprovalWhat/,
    );
    expect(app).toMatch(/Successfully done — \$\{bannerWhat\(/);
    expect(app).toMatch(/Denied — \$\{bannerWhat\(/);
  });

  it("banner chat column jitna wide + center + ek line truncate hai", () => {
    const css = readFileSync("src/styles.css", "utf8");
    // Chat column ka source: .col max-width 720px, center.
    expect(css).toMatch(/\.col \{ max-width: 720px; margin: 0 auto;/);
    const success = css.match(/^\.success \{[^}]*\}/m)?.[0] ?? "";
    expect(success).toContain("max-width: 720px");
    expect(success).toMatch(/margin: 0 auto/);
    expect(success).toContain("white-space: nowrap");
    expect(success).toContain("overflow: hidden");
    expect(success).toContain("text-overflow: ellipsis");
    // Tablet (768-1100) par column 860 hota hai, banner bhi saath.
    expect(css).toMatch(
      /@media \(min-width: 768px\) and \(max-width: 1100px\) \{\s*\.col, \.projects-bar, \.success \{ max-width: 860px; \}/,
    );
    // Mobile (390px) par column jaisi side padding, overflow nahi.
    expect(css).toMatch(/\.col, \.composer, \.success \{ padding-left: 14px; padding-right: 14px; \}/);
  });
});

function mockViewport(desktop: boolean) {
  window.matchMedia = ((q: string) => ({
    matches: q.includes("min-width: 768px") ? desktop : false,
    media: q,
    addEventListener: () => {},
    removeEventListener: () => {},
  })) as unknown as typeof window.matchMedia;
}

function creepIn10s(desktop: boolean): number {
  mockViewport(desktop);
  vi.useFakeTimers();
  render(<TeddyWalk stage="reading" />);
  const bear = screen.getByTestId("teddy-walk-bear") as HTMLImageElement;
  const start = Number(bear.dataset.pos);
  act(() => {
    vi.advanceTimersByTime(10000);
  });
  const moved = Number(bear.dataset.pos) - start;
  cleanup();
  vi.useRealTimers();
  return moved;
}

describe("bear desktop slow, mobile waisa hi (Teji 2026-12-18 18:20)", () => {
  it("mobile creep ~1%/s hi rehta hai (10s me ~10)", () => {
    const moved = creepIn10s(false);
    expect(moved).toBeGreaterThanOrEqual(8);
    expect(moved).toBeLessThanOrEqual(12);
  });

  it("desktop creep mobile se slow hai (10s me ~4, 50% tak nahi bhagta)", () => {
    const desktop = creepIn10s(true);
    const mobile = creepIn10s(false);
    expect(desktop).toBeLessThan(mobile);
    expect(desktop).toBeGreaterThanOrEqual(3);
    expect(desktop).toBeLessThanOrEqual(5);
  });
});
