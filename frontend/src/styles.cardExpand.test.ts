import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";

// Card expand entrance (Teji 2026-12-18, motion reel ka 5th motion):
// Dot ke ALL cards screen par ease-out se aayen — fast first, then
// slow, 350ms. Ek shared keyframes + ek shared selector list, har
// card me alag copy nahi. Colours/size/position untouched.
const css = readFileSync(join(import.meta.dirname, "styles.css"), "utf8");

// Screen par aane wale sab card surfaces (audit 2026-12-18):
// .approval = approval/FixBot/forge/camera/browser/credential +
// CardShell (Memory/Documents/Inbox) + capability/forged-skill cards
// .card = pane cards (settings/skills/connectors/goals/devices/...)
const CARD_SELECTORS = [
  ".approval",
  ".card",
  ".file-card",
  ".failure-card",
  ".src-card",
  ".onboarding-card",
  ".toast",
  ".palette",
  ".install-prompt",
  ".notice",
  ".hist-notice",
  ".plus-menu",
  ".prompt-menu",
  ".empty-state",
];

describe("card expand entrance (350ms ease-out, sab cards)", () => {
  it("shared keyframes: halka expand, layout jump nahi", () => {
    expect(css).toMatch(/@keyframes\s+card-expand\s*\{/);
    const frames =
      css.match(/@keyframes\s+card-expand\s*\{([\s\S]*?)\n\}/)?.[1] ?? "";
    expect(frames).toMatch(/from\s*\{[^}]*opacity:\s*0/);
    // scale/translate alag properties: animation kisi card ke
    // apne transform (popup centering) ko override nahi karta —
    // transform:none wala purana rule Camera panel ko screen ke
    // bahar dhakel raha tha (Teji screenshot 2026-12-18).
    expect(frames).toMatch(/scale:\s*0\.9\d/);
    expect(frames).toMatch(/translate:\s*0\s+6px/);
    expect(frames).toMatch(/to\s*\{[^}]*opacity:\s*1/);
    expect(frames).not.toMatch(/transform\s*:/);
  });

  it("sab card selectors ek hi shared rule me 350ms ease-out", () => {
    // Shared rule = wo block jisme animation: card-expand hai; uske
    // selector list me har card class hona chahiye.
    const m = css.match(/([^{}]+)\{\s*animation:\s*card-expand\s+350ms\s+ease-out/);
    expect(m, "shared card-expand rule missing").not.toBeNull();
    const selectors = (m?.[1] ?? "").split(",").map((s) => s.trim());
    for (const sel of CARD_SELECTORS) {
      expect(selectors, `${sel} shared rule me nahi`).toContain(sel);
    }
  });

  it("reduced-motion par card animation band", () => {
    const reduced =
      css
        .match(
          /@media\s*\(prefers-reduced-motion:\s*reduce\)\s*\{([\s\S]*?)\n\}/g,
        )
        ?.join("\n") ?? "";
    expect(reduced).toMatch(/\.approval[^{]*\{[^}]*animation:\s*none/);
  });

  it("existing animations regress nahi (live-cursor/live-pulse)", () => {
    expect(css).toMatch(/@keyframes\s+live-blink/);
    expect(css).toMatch(/@keyframes\s+live-pulse/);
    expect(css).toMatch(/\.live-cursor\s*\{[^}]*animation:\s*live-blink/);
  });
});
