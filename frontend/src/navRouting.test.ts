import { describe, expect, it } from "vitest";
import { routeSelect } from "./navRouting";
import { NAV_ITEMS } from "./sections";
import { SECTIONS } from "./sections";

describe("nav routing (chunk 2b)", () => {
  it("nav has exactly chat, inbox, approvals, browser-agent", () => {
    expect(NAV_ITEMS.map((n) => n.id)).toEqual([
      "chat",
      "inbox",
      "approvals",
      "browser-agent",
    ]);
  });
  it("kept entries open their own section", () => {
    for (const id of ["chat", "inbox", "approvals"] as const)
      expect(routeSelect(id)).toEqual({ kind: "section", id });
  });
  it("browser-agent is a card focus, not a pane", () => {
    expect(routeSelect("browser-agent")).toEqual({ kind: "browser" });
  });
  it("every moved section routes to a settings anchor", () => {
    const moved = SECTIONS.map((s) => s.id).filter(
      (id) => !["chat", "inbox", "approvals", "browser-agent", "voice"].includes(id),
    );
    for (const id of moved) {
      const r = routeSelect(id);
      expect(r.kind).toBe("settings");
      if (r.kind === "settings") expect(r.anchor).toMatch(/^settings\./);
    }
  });
  it("settings itself routes to settings with no anchor", () => {
    expect(routeSelect("settings")).toEqual({ kind: "settings", anchor: null });
  });
  it("voice keeps its own pane (autoListen needs it)", () => {
    expect(routeSelect("voice")).toEqual({ kind: "section", id: "voice" });
  });
});
