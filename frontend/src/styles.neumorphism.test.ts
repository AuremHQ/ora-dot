import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";

// Neumorphism / Soft UI (Teji 2026-12-18, reel trick): card ka
// background page (canvas) jaisa hi, do shadows — dark bottom-right,
// light top-left — card page se ubhra hua lage. Reel ki warning:
// contrast low hota hai, isliye text vars wahi dark/ink rahen aur
// Approve jaise important button par ye style akele na lage.
const css = readFileSync(join(import.meta.dirname, "styles.css"), "utf8");
const tokens = readFileSync(join(import.meta.dirname, "tokens.css"), "utf8");

// Raised soft-UI cards: page-bg + dual shadow.
const RAISED = [
  ".approval",
  ".card",
  ".file-card",
  ".onboarding-card",
  ".src-card",
];

describe("neumorphism soft UI cards", () => {
  it("shadow vars derive from the existing canvas, both themes automatic", () => {
    expect(css).toMatch(
      /--neu-dark:\s*color-mix\(in srgb, var\(--canvas\)[^)]*black\)/,
    );
    expect(css).toMatch(
      /--neu-light:\s*color-mix\(in srgb, var\(--canvas\)[^)]*white\)/,
    );
    // Naye brand colours nahi: tokens.css ke hex wahi purane.
    expect(tokens).toContain("--canvas: #0b0d11");
    expect(tokens).toContain("--canvas: #f8fafc");
  });

  it("raised cards: bg canvas + dark bottom-right, light top-left shadow", () => {
    const m = css.match(/([^{}]+)\{\s*background:\s*var\(--canvas\);\s*box-shadow:\s*6px 6px 12px var\(--neu-dark\),\s*-6px -6px 12px var\(--neu-light\)/);
    expect(m, "shared neumorphism rule missing").not.toBeNull();
    const selectors = (m?.[1] ?? "").split(",").map((s) => s.trim());
    for (const sel of RAISED) {
      expect(selectors, `${sel} soft-UI rule me nahi`).toContain(sel);
    }
  });

  it("failure-card keeps its semantic amber bg, gains only the dual shadow", () => {
    expect(css).toMatch(
      /\.failure-card\s*\{[^}]*background:\s*var\(--warn-soft\)[^}]*box-shadow:\s*6px 6px 12px var\(--neu-dark\),\s*-6px -6px 12px var\(--neu-light\)/,
    );
  });

  it("Approve button keeps its strong style, not neumorphism alone", () => {
    expect(css).toMatch(
      /\.btn\.primary\s*\{[^}]*background:\s*var\(--accent\)/,
    );
    const neu = css.match(/([^{}]+)\{\s*background:\s*var\(--canvas\);\s*box-shadow:[^}]*\}/)?.[1] ?? "";
    expect(neu).not.toContain(".btn");
  });

  it("after the glow halo the card soft shadow comes back", () => {
    const frames =
      css.match(/@keyframes\s+approval-glow-halo\s*\{([\s\S]*?)\n\}/)?.[1] ?? "";
    // Har frame me neu shadow maujood — glow fade ke baad card flat na ho.
    expect(frames.match(/var\(--neu-dark\)/g)?.length).toBeGreaterThanOrEqual(3);
    expect(frames.match(/var\(--neu-light\)/g)?.length).toBeGreaterThanOrEqual(3);
  });

  it("card-expand + teddy + daynight do not regress", () => {
    expect(css).toMatch(/@keyframes\s+card-expand/);
    expect(css).toMatch(/\.teddy-walk-bear\s*\{/);
    expect(css).toMatch(/\.daynight-switch\s*\{/);
  });
});
