// Sidebar v3 chunk 2b: where a section id goes when it is selected.
// Pure, so a test can pin every old id to its new place.
import { itemForSection } from "./settingsGroups";
import type { SectionId } from "./sections";

export type NavTarget =
  | { kind: "section"; id: SectionId }
  | { kind: "settings"; anchor: string | null }
  | { kind: "browser" };

const OWN_PANE: SectionId[] = ["chat", "inbox", "approvals", "voice"];

export function routeSelect(id: SectionId): NavTarget {
  if (id === "browser-agent") return { kind: "browser" };
  if (id === "settings") return { kind: "settings", anchor: null };
  if (OWN_PANE.includes(id)) return { kind: "section", id };
  const item = itemForSection(id);
  if (item) return { kind: "settings", anchor: item.anchor };
  return { kind: "section", id };
}
