// Sidebar v3 chunk 2a: the 7 Settings groups and the search index.
// Pure data + helpers so a test can pin every old home to a group.
import type { SectionId } from "./sections";

export type GroupId =
  | "general"
  | "automation"
  | "connections"
  | "library"
  | "security"
  | "bots"
  | "voice";

/** What an item renders: an existing pane by its old section id, the
 * existing Settings pages, the Goals page, or the bots manager. */
export type ItemKind =
  | { kind: "pane"; section: SectionId }
  | { kind: "settings-pages" }
  | { kind: "goals" }
  | { kind: "bots" }
  | { kind: "forged-skills" };

export interface SettingsItem {
  /** Anchor id: settings.<group>.<item>. */
  anchor: string;
  label: string;
  keywords: string;
  what: ItemKind;
}

export interface SettingsGroup {
  id: GroupId;
  label: string;
  items: SettingsItem[];
}

const it = (
  group: GroupId,
  key: string,
  label: string,
  keywords: string,
  what: ItemKind,
): SettingsItem => ({ anchor: `settings.${group}.${key}`, label, keywords, what });

export const GROUPS: SettingsGroup[] = [
  {
    id: "general",
    label: "General",
    items: [
      it("general", "settings", "General, model, notifications, privacy", "theme language model approval shortcuts about", { kind: "settings-pages" }),
      it("general", "profile", "Profile", "name owner about me", { kind: "pane", section: "profile" }),
    ],
  },
  {
    id: "automation",
    label: "Automation",
    items: [
      it("automation", "triggers", "Triggers", "tasks schedule cron webhook drafts pause", { kind: "pane", section: "tasks" }),
      it("automation", "goals", "Goals", "goal runner website customers ads skill", { kind: "goals" }),
    ],
  },
  {
    id: "connections",
    label: "Connections",
    items: [
      it("connections", "connectors", "Connectors", "gmail mcp github accounts", { kind: "pane", section: "connectors" }),
      it("connections", "devices", "Devices", "phone pairing computer", { kind: "pane", section: "devices" }),
      it("connections", "vault", "Vault", "keys secrets passwords names", { kind: "pane", section: "vault" }),
    ],
  },
  {
    id: "library",
    label: "Library",
    items: [
      it("library", "documents", "Documents", "files upload search pdf", { kind: "pane", section: "documents" }),
      it("library", "notes", "Notes", "note write", { kind: "pane", section: "notes" }),
      it("library", "plugins", "Plugins", "skills extensions install", { kind: "pane", section: "skills" }),
      it("library", "forged-skills", "Forged skills", "forged self-made skills disable delete registry", { kind: "forged-skills" }),
      it("library", "media", "Media", "studio image audio video", { kind: "pane", section: "studio" }),
    ],
  },
  {
    id: "security",
    label: "Security",
    items: [
      it("security", "permissions", "Permissions", "allow caps spend scope approvals", { kind: "pane", section: "permissions" }),
      it("security", "memory", "Memory", "remember forget approved proposals", { kind: "pane", section: "memory" }),
    ],
  },
  {
    id: "bots",
    label: "Bots & Playbook",
    items: [
      it("bots", "manage", "Bots and playbook", "bot edit new export import playbook instructions", { kind: "bots" }),
    ],
  },
  {
    id: "voice",
    label: "Voice & Media",
    items: [
      it("voice", "voice", "Voice", "speak listen microphone piper", { kind: "pane", section: "voice" }),
    ],
  },
];

/** Every old section id that lives in Settings maps to exactly one item. */
export function itemForSection(section: string): SettingsItem | null {
  for (const g of GROUPS)
    for (const i of g.items)
      if (i.what.kind === "pane" && i.what.section === section) return i;
  return null;
}

export function groupOf(anchor: string): SettingsGroup | null {
  const gid = anchor.split(".")[1];
  return GROUPS.find((g) => g.id === gid) ?? null;
}

/** Substring search over label + keywords + group name. Empty = []. */
export function searchItems(query: string): SettingsItem[] {
  const q = query.trim().toLowerCase().slice(0, 80);
  if (!q) return [];
  const out: SettingsItem[] = [];
  for (const g of GROUPS)
    for (const i of g.items) {
      const hay = `${i.label} ${i.keywords} ${g.label}`.toLowerCase();
      if (hay.includes(q)) out.push(i);
    }
  return out;
}

/** "settings.automation.goals" / "settings.automation" -> anchor. */
export function resolveAnchor(home: string): string | null {
  for (const g of GROUPS) {
    if (home === `settings.${g.id}`) return g.items[0].anchor;
    for (const i of g.items) if (i.anchor === home) return i.anchor;
  }
  if (home === "settings.bots") return "settings.bots.manage";
  if (home === "settings.voice") return "settings.voice.voice";
  if (home === "settings.connections.vault") return "settings.connections.vault";
  return null;
}
