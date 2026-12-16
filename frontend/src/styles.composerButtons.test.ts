import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";

// Composer buttons keep a fixed height (Teji screenshot, 2026-12-15):
// when the input card grows (long text / popover), + / Jarvis / Send
// must NOT stretch tall with it. They stay 42px — the textarea's
// one-line height — pinned to the bottom of the row.
const css = readFileSync(join(import.meta.dirname, "styles.css"), "utf8");

function rule(selector: string): string {
  const m = css.match(
    new RegExp(`${selector.replace(".", "\\.")}\\s*\\{([^}]*)\\}`),
  );
  return m ? m[1] : "";
}

// Jarvis moved to the top header (#169, Teji 2026-12-15), so its slot
// is no longer a bottom-pinned composer button: it is centred in the
// header (pinned below). The toggle keeps the fixed 42px / no-stretch
// rule, but it has a base rule AND a phone override, so it is read
// from every rule block of that name, not just the first.
const BUTTONS = [
  ".plus-wrap",
  ".plus",
  ".mic-slot",
  ".send",
  ".chat-clear",
];

function allRules(selector: string): string {
  const re = new RegExp(`${selector.replace(".", "\\.")}\\s*\\{([^}]*)\\}`, "g");
  return [...css.matchAll(re)].map((m) => m[1]).join("\n");
}

describe("composer buttons fixed height", () => {
  it("input row aligns children to the bottom", () => {
    expect(rule(".input-row")).toContain("align-items: flex-end");
  });

  it.each(BUTTONS)("%s does not stretch with the card", (sel) => {
    const r = rule(sel);
    expect(r).not.toContain("align-self: stretch");
    expect(r).toContain("align-self: flex-end");
    expect(r).toContain("height: 42px");
  });

  it(".jarvis-toggle keeps 42px, bottom-aligned, never stretches", () => {
    const r = allRules(".jarvis-toggle");
    expect(r).not.toContain("align-self: stretch");
    expect(r).toContain("align-self: flex-end");
    expect(r).toContain("height: 42px");
  });

  it(".jarvis-slot sits centred in the header, not stretched", () => {
    const r = rule(".jarvis-slot");
    expect(r).not.toContain("align-self: stretch");
    expect(r).toContain("align-self: center");
  });
});
