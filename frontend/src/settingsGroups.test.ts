import { describe, expect, it } from "vitest";
import { ALIAS_MAP } from "./sectionAlias";
import { SECTIONS } from "./sections";
import {
  GROUPS,
  groupOf,
  itemForSection,
  resolveAnchor,
  searchItems,
} from "./settingsGroups";

describe("settings groups", () => {
  it("has exactly the 7 groups, in order", () => {
    expect(GROUPS.map((g) => g.label)).toEqual([
      "General",
      "Automation",
      "Connections",
      "Library",
      "Security",
      "Bots & Playbook",
      "Voice & Media",
    ]);
  });
  it("anchors are unique and shaped settings.<group>.<item>", () => {
    const all = GROUPS.flatMap((g) => g.items.map((i) => i.anchor));
    expect(new Set(all).size).toBe(all.length);
    for (const g of GROUPS)
      for (const i of g.items)
        expect(i.anchor.startsWith(`settings.${g.id}.`)).toBe(true);
  });
  it("every old id that lives in Settings has a home item", () => {
    for (const [id, home] of Object.entries(ALIAS_MAP)) {
      if (!home.startsWith("settings.") || home === "settings") continue;
      if (id === "goals" || id === "bots") continue;
      expect(itemForSection(id), `${id} has no item`).not.toBeNull();
    }
  });
  it("every alias home under settings resolves to an anchor", () => {
    for (const home of new Set(Object.values(ALIAS_MAP))) {
      if (!home.startsWith("settings.")) continue;
      expect(resolveAnchor(home), home).not.toBeNull();
    }
  });
  it("pane items point at real section ids", () => {
    const real = new Set(SECTIONS.map((s) => s.id as string));
    for (const g of GROUPS)
      for (const i of g.items)
        if (i.what.kind === "pane") expect(real.has(i.what.section)).toBe(true);
  });
  it("search: empty -> none; matches label, keyword; case-insensitive", () => {
    expect(searchItems("")).toEqual([]);
    expect(searchItems("   ")).toEqual([]);
    expect(searchItems("GOALS").map((i) => i.anchor)).toContain("settings.automation.goals");
    expect(searchItems("playbook")[0].anchor).toBe("settings.bots.manage");
    expect(searchItems("zzzz-nothing")).toEqual([]);
  });
  it("search tolerates regex characters and huge input", () => {
    expect(searchItems("(.*[")).toEqual([]);
    expect(searchItems("a".repeat(5000))).toEqual([]);
  });
  it("groupOf finds the group", () => {
    expect(groupOf("settings.security.memory")?.id).toBe("security");
    expect(groupOf("nope")).toBeNull();
  });
});
