import { describe, expect, it } from "vitest";
import { GO_TO_COMMANDS, registryProblems } from "./commandRegistry";
import {
  ALIAS_MAP,
  NEW_HOMES,
  allLegacyIds,
  parseLegacyLocation,
  resolveLegacy,
} from "./sectionAlias";
import { INSPECTOR_TABS, SECTIONS } from "./sections";

describe("Test A — alias map covers the REAL ids", () => {
  it("every real section id resolves to a new home", () => {
    for (const s of SECTIONS) {
      expect(ALIAS_MAP[s.id], s.id).toBeTruthy();
      expect(resolveLegacy(s.id).fallback, s.id).toBe(false);
    }
  });
  it("every inspector tab and settings resolve", () => {
    for (const t of INSPECTOR_TABS) expect(ALIAS_MAP[t.id], t.id).toBeTruthy();
    expect(ALIAS_MAP.settings).toBe("settings");
  });
  it("matches the agreed table exactly", () => {
    expect(ALIAS_MAP).toMatchObject({
      "browser-agent": "chat.card.browser",
      tasks: "settings.automation",
      inbox: "inbox",
      studio: "settings.library.media",
      vault: "settings.connections.vault",
      documents: "settings.library.documents",
      notes: "settings.library.notes",
      voice: "settings.voice",
      skills: "settings.library.plugins",
      memory: "settings.security.memory",
      connectors: "settings.connections",
      devices: "settings.connections.devices",
      permissions: "settings.security",
      profile: "settings.general",
      sources: "inspector.sources",
      activity: "inspector.activity",
      goals: "settings.automation.goals",
    });
  });
  it("browser-agent resolves to the chat card with no nav item needed", () => {
    const r = resolveLegacy("browser-agent");
    expect(r.home).toBe("chat.card.browser");
    expect(r.fallback).toBe(false);
    // The map answers without consulting the nav list at all.
    expect(ALIAS_MAP["browser-agent"]).toBe("chat.card.browser");
  });
  it("has no key that is neither a real id nor a declared new name", () => {
    const real = new Set(allLegacyIds());
    for (const k of Object.keys(ALIAS_MAP)) {
      expect(real.has(k) || k === "goals" || k === "bots", k).toBe(true);
    }
  });
  it("new homes are a closed list", () => {
    expect(NEW_HOMES.length).toBeGreaterThan(10);
  });
});

describe("Patch 5 — old anchors and URLs never 404", () => {
  it("every old id opens something in the app today, in every URL form", () => {
    for (const id of allLegacyIds()) {
      for (const [search, hash, path] of [
        ["", `#${id}`, "/"],
        ["", `#/${id}`, "/"],
        ["", `#section=${id}`, "/"],
        [`?section=${id}`, "", "/"],
        [`?tab=${id}`, "", "/"],
        ["", "", `/${id}`],
      ] as const) {
        const r = parseLegacyLocation(search, hash, path);
        expect(r, `${id} via ${search}${hash}${path}`).not.toBeNull();
        expect(r!.fallback).toBe(false);
        expect(r!.legacyId).toBe(id);
        expect(NEW_HOMES).toContain(r!.home);
        expect(
          r!.openAs === "settings" || SECTIONS.some((s) => s.id === r!.openAs),
        ).toBe(true);
      }
    }
  });
  it("an unknown id lands in the chat, never a blank page", () => {
    const r = parseLegacyLocation("", "#no-such-thing", "/");
    expect(r).toMatchObject({ openAs: "chat", fallback: true });
  });
  it("a plain load is left alone", () => {
    expect(parseLegacyLocation("", "", "/")).toBeNull();
    expect(parseLegacyLocation("", "", "/index.html")).toBeNull();
    expect(parseLegacyLocation("?ask=hi", "", "/")).toBeNull();
  });
  it("an unrelated path is not hijacked", () => {
    expect(parseLegacyLocation("", "", "/assets")).toBeNull();
    expect(parseLegacyLocation("", "", "/api/health")).toBeNull();
  });
  it("hostile input never throws and never hits Object.prototype", () => {
    for (const bad of ["__proto__", "constructor", "toString", "%E0%A4%A", "", "  ", "A".repeat(5000), "../etc", "vault/../x", null, undefined, 42, {}]) {
      const r = resolveLegacy(bad as unknown);
      expect(r.fallback).toBe(true);
      expect(r.openAs).toBe("chat");
    }
    expect(() => parseLegacyLocation("?section=%E0%A4%A", "#%E0%A4%A", "/%E0%A4%A")).not.toThrow();
  });
  it("case and spaces are forgiven", () => {
    expect(resolveLegacy(" Vault ").legacyId).toBe("vault");
  });
  it("old inspector tabs ask for their tab", () => {
    expect(resolveLegacy("activity").inspectorTab).toBe("activity");
    expect(resolveLegacy("sources").inspectorTab).toBe("sources");
  });
});

describe("explicit command registry", () => {
  it("is internally consistent", () => {
    expect(registryProblems()).toEqual([]);
  });
  it("has a command for every nav section except chat", () => {
    const have = new Set(GO_TO_COMMANDS.map((c) => c.legacyId));
    for (const s of SECTIONS.filter((x) => x.id !== "chat")) {
      expect(have.has(s.id), s.id).toBe(true);
    }
  });
  it("keeps the old command ids and labels", () => {
    for (const s of SECTIONS.filter((x) => x.id !== "chat")) {
      const c = GO_TO_COMMANDS.find((x) => x.id === `go-${s.id}`);
      expect(c?.label, s.id).toBe(`Go to ${s.label}`);
      expect(c?.section).toBe(s.id);
    }
  });
});
