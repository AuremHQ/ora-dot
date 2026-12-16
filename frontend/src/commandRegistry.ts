/* Sidebar v3 (Chunk 1): the explicit command registry for Ctrl+K.
 *
 * Palette "Go to" commands used to be built by mapping over the nav
 * sections, so removing a nav row silently removed its command.
 * Now every destination is listed here BY HAND, with the id it had
 * before and the home it has after the refactor. A section can leave
 * the nav and its command stays — MOVE-DON'T-DELETE. */

import { ALIAS_MAP, type NewHome } from "./sectionAlias";
import type { SectionId } from "./sections";

export interface GoToEntry {
  /** Command id — same as the old auto-built one (`go-<section>`). */
  id: string;
  label: string;
  /** The old section / tab id this command stands for. */
  legacyId: string;
  /** Its home after the refactor (must be in the alias map). */
  home: NewHome;
  /** Pane App opens when the command runs today. */
  section: SectionId;
  /** Settings anchor to focus when section is "settings". */
  settingsAnchor?: string;
}

export const GO_TO_COMMANDS: GoToEntry[] = [
  { id: "go-inbox", label: "Go to Drop Inbox", legacyId: "inbox", home: "inbox", section: "inbox" },
  { id: "go-documents", label: "Go to Documents & Links", legacyId: "documents", home: "settings.library.documents", section: "documents" },
  { id: "go-notes", label: "Go to Notes", legacyId: "notes", home: "settings.library.notes", section: "notes" },
  { id: "go-approvals", label: "Go to Approvals", legacyId: "approvals", home: "approvals", section: "approvals" },
  { id: "go-tasks", label: "Go to Triggers", legacyId: "tasks", home: "settings.automation", section: "tasks" },
  { id: "go-browser-agent", label: "Go to Browser Agent", legacyId: "browser-agent", home: "chat.card.browser", section: "browser-agent" },
  { id: "go-studio", label: "Go to Media Studio", legacyId: "studio", home: "settings.library.media", section: "studio" },
  { id: "go-voice", label: "Go to Voice", legacyId: "voice", home: "settings.voice", section: "voice" },
  { id: "go-skills", label: "Go to Skills & Plugins", legacyId: "skills", home: "settings.library.plugins", section: "skills" },
  { id: "go-memory", label: "Go to Memory", legacyId: "memory", home: "settings.security.memory", section: "memory" },
  { id: "go-vault", label: "Go to Secrets", legacyId: "vault", home: "settings.connections.vault", section: "vault" },
  { id: "go-connectors", label: "Go to Connectors", legacyId: "connectors", home: "settings.connections", section: "connectors" },
  { id: "go-devices", label: "Go to Devices", legacyId: "devices", home: "settings.connections.devices", section: "devices" },
  { id: "go-permissions", label: "Go to Permissions", legacyId: "permissions", home: "settings.security", section: "permissions" },
  { id: "go-profile", label: "Go to Profile", legacyId: "profile", home: "settings.general", section: "profile" },
  { id: "go-goals", label: "Go to Goals", legacyId: "goals", home: "settings.automation.goals", section: "settings", settingsAnchor: "settings.automation.goals" },
  { id: "go-bots", label: "Go to Bots & Playbook", legacyId: "bots", home: "settings.bots", section: "settings", settingsAnchor: "settings.bots.manage" },
];

/** Internal consistency check used by the tests and by dev builds. */
export function registryProblems(): string[] {
  const problems: string[] = [];
  const ids = new Set<string>();
  for (const c of GO_TO_COMMANDS) {
    if (ids.has(c.id)) problems.push(`duplicate command id ${c.id}`);
    ids.add(c.id);
    if (ALIAS_MAP[c.legacyId] !== c.home) {
      problems.push(`${c.id}: home differs from the alias map`);
    }
  }
  return problems;
}
