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

const BUTTONS = [
  ".plus-wrap",
  ".plus",
  ".mic-slot",
  ".jarvis-slot",
  ".jarvis-toggle",
  ".send",
  ".chat-clear",
];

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
});
