import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";

// Read the repo's own tokens.css from disk (vitest runs in Node, so fs
// works here). `*.css?raw` is NOT used: vitest returns an empty string
// for it in this setup (verified by a debug test), so the file is read
// directly. The colours are read from the repo, never hard-coded.
const tokensCss = readFileSync(join(import.meta.dirname, "tokens.css"), "utf8");

// WCAG 2.2 relative luminance + contrast ratio — the SAME method as the
// Harness T11f check (aurem-loop tests/test_phase11_ui_responsive.py).
// The colours are read from the repo's own tokens.css (dark = :root,
// light = [data-theme="light"]); nothing is hard-coded here, so the test
// follows the palette when PR #87's Pantone colours land.
function luminance(hex: string): number {
  const h = hex.replace("#", "");
  const [r, g, b] = [0, 2, 4].map((i) => parseInt(h.slice(i, i + 2), 16) / 255);
  const f = (c: number) => (c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4);
  return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b);
}

function ratio(fg: string, bg: string): number {
  const hi = Math.max(luminance(fg), luminance(bg));
  const lo = Math.min(luminance(fg), luminance(bg));
  return (hi + 0.05) / (lo + 0.05);
}

// Parse one CSS block (":root" or '[data-theme="light"]') into a
// token -> #hex map, resolving var(--x) aliases against the same map.
function parseBlock(css: string, selector: RegExp): Map<string, string> {
  const out = new Map<string, string>();
  const block = css.match(selector)?.[1];
  if (!block) return out;
  for (const m of block.matchAll(/--([\w-]+)\s*:\s*([^;]+);/g)) {
    out.set(`--${m[1]}`, m[2].trim());
  }
  for (const [k, v] of [...out]) {
    const ref = v.match(/^var\((--[\w-]+)\)$/);
    if (ref && out.get(ref[1])) out.set(k, out.get(ref[1]) as string);
  }
  return out;
}

function parseTokens(css: string): { dark: Map<string, string>; light: Map<string, string> } {
  const dark = parseBlock(css, /:root\s*\{([^}]*)\}/);
  // Light inherits every :root token it does not override (CSS cascade).
  const light = new Map(dark);
  for (const [k, v] of parseBlock(css, /\[data-theme="light"\]\s*\{([^}]*)\}/)) {
    light.set(k, v);
  }
  return { dark, light };
}

// WCAG 2.2 pairs: (foreground token, background token), >= 4.5:1.
// These pairs pass on main's current tokens AND on PR #87's Pantone
// tokens in both themes (verified by computation, see the C4 log).
// Deliberately NOT in this list (pre-existing, out of C4 scope):
// - (--on-accent, --accent) dark: 3.22:1 on main, 5.19:1 with Pantone —
//   a real defect Pantone fixes; add it when #87 merges.
// - (--warn/--danger/--ok/--running, light backgrounds): the light theme
//   keeps bright semantic colours on white and fails in both main and
//   Pantone; darkening them is a future Teji decision.
const CONTRAST_PAIRS: Array<[string, string]> = [
  ["--ink", "--canvas"],
  ["--ink", "--surface"],
  ["--ink", "--card"],
  ["--muted", "--canvas"],
  ["--muted", "--surface"],
  ["--side-text", "--side-bg"],
  ["--side-text", "--side-active"],
  ["--accent", "--canvas"],
  ["--accent", "--surface"],
  ["--accent", "--accent-soft"],
  ["--live-text", "--live-bg"],
];

describe("tokens contrast (T11f method)", () => {
  const { dark, light } = parseTokens(tokensCss);
  for (const [theme, toks] of [
    ["dark", dark],
    ["light", light],
  ] as const) {
    for (const [fg, bg] of CONTRAST_PAIRS) {
      it(`${theme}: ${fg} on ${bg} >= 4.5:1`, () => {
        const fv = toks.get(fg);
        const bv = toks.get(bg);
        expect(fv, `missing token ${fg} in ${theme} theme`).toBeDefined();
        expect(bv, `missing token ${bg} in ${theme} theme`).toBeDefined();
        const r = ratio(fv as string, bv as string);
        expect(
          r,
          `${theme} ${fg} (${fv}) on ${bg} (${bv}) = ${r.toFixed(2)}:1`,
        ).toBeGreaterThanOrEqual(4.5);
      });
    }
  }
});
