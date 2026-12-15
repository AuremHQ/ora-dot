import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";

// Unslop pass (Dec 14): labels are sentence case without wide tracking,
// chips/tags are boxed (8px/6px) not pills, numbers are tabular.
// Colours are untouched by that pass and are not asserted here.
const css = readFileSync(join(import.meta.dirname, "styles.css"), "utf8");

function rule(selector: string): string {
  const m = css.match(new RegExp(`${selector.replace(".", "\\.")}\\s*\\{([^}]*)\\}`));
  return m ? m[1] : "";
}

describe("styles unslop", () => {
  it("palette group label is not uppercase wide-tracked", () => {
    const r = rule(".palette-group");
    expect(r).not.toContain("text-transform: uppercase");
    expect(r).not.toContain("letter-spacing: 0.06em");
    expect(r).toContain("font-weight: 600");
  });
  it("nav group label tracking is tight and weight 600", () => {
    const r = rule(".nav-group-label");
    expect(r).toContain("letter-spacing: 0.02em");
    expect(r).toContain("font-weight: 600");
  });
  it("chips and tags are boxed, not pills", () => {
    expect(rule(".chat-chip")).toContain("border-radius: 8px");
    expect(rule(".hist-filter")).toContain("border-radius: 8px");
    expect(rule(".tag")).toContain("border-radius: 6px");
  });
  it("body numbers are tabular", () => {
    expect(rule("body")).toContain("font-variant-numeric: tabular-nums");
  });
});
