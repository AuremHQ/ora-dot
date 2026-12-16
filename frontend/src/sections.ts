/* The 15 sidebar sections, in the brief's order, grouped for the
 * compact UI (Nov 2026). LIVE = exists in the app today, wired to
 * a real API — the pill means exactly that. APPROVED = design
 * agreed, feature not built. PLANNED = asked for, not built.
 * TARGET = P2 target state, not built. Profile is live: its pane
 * is the real settings screen (GET/PUT /api/profile, token
 * rotation), not a placeholder. Permissions is live: per-tool and
 * per-site rules plus the model-integrity pin (v2 lane L).
 *
 * Activity and Cited Sources are NOT nav sections any more: they
 * live as tabs in the right Inspector (see INSPECTOR_TABS below),
 * which is why their labels still appear in this file. */

export type SectionId =
  | "chat"
  | "browser-agent"
  | "approvals"
  | "tasks"
  | "documents"
  | "inbox"
  | "vault"
  | "memory"
  | "notes"
  | "devices"
  | "sources"
  | "voice"
  | "activity"
  | "studio"
  | "skills"
  | "connectors"
  | "profile"
  | "permissions"
  // Settings is a section too, but it is NOT in SECTIONS below: it
  // opens from the gear at the bottom of the sidebar (spec 12), not
  // from a nav row.
  | "settings";

export type SectionStatus = "live" | "approved" | "planned" | "target";

export type SectionGroup = "CORE" | "WORK" | "STUDIO" | "SYSTEM";

export interface Section {
  id: SectionId;
  label: string;
  status: SectionStatus;
  group: SectionGroup;
}

export const SECTION_GROUPS: SectionGroup[] = [
  "CORE",
  "WORK",
  "STUDIO",
  "SYSTEM",
];

export const SECTIONS: Section[] = [
  // CORE
  { id: "chat", label: "Chat", status: "live", group: "CORE" },
  { id: "inbox", label: "Drop Inbox", status: "live", group: "CORE" },
  {
    id: "documents",
    label: "Documents & Links",
    status: "live",
    group: "CORE",
  },
  { id: "notes", label: "Notes", status: "live", group: "CORE" },
  // WORK
  { id: "approvals", label: "Approvals", status: "live", group: "WORK" },
  {
    id: "tasks",
    label: "Triggers",
    status: "live",
    group: "WORK",
  },
  {
    id: "browser-agent",
    label: "Browser Agent",
    status: "live",
    group: "WORK",
  },
  // STUDIO
  { id: "studio", label: "Media Studio", status: "live", group: "STUDIO" },
  { id: "voice", label: "Voice", status: "live", group: "STUDIO" },
  {
    id: "skills",
    label: "Skills & Plugins",
    status: "live",
    group: "STUDIO",
  },
  // SYSTEM
  { id: "memory", label: "Memory", status: "live", group: "SYSTEM" },
  { id: "vault", label: "Secrets", status: "live", group: "SYSTEM" },
  {
    id: "connectors",
    label: "Connectors",
    status: "live",
    group: "SYSTEM",
  },
  { id: "devices", label: "Devices", status: "live", group: "SYSTEM" },
  {
    id: "permissions",
    label: "Permissions",
    status: "live",
    group: "SYSTEM",
  },
  { id: "profile", label: "Profile", status: "live", group: "SYSTEM" },
];

/** Inspector tabs (right panel): Activity is the audit log, Cited
 * Sources is the P2 target-state pane — neither is a nav section. */
export const INSPECTOR_TABS = [
  { id: "activity", label: "Activity", status: "live" },
  { id: "sources", label: "Cited Sources", status: "target" },
] as const;

export const STATUS_TAG: Record<SectionStatus, string> = {
  live: "LIVE",
  approved: "APPROVED",
  planned: "PLANNED",
  target: "TARGET",
};

/** Sidebar v3 chunk 2b: the nav is five things. Chat, Drop Inbox,
 * Approvals, Browser (only while a run is active) and the Settings
 * gear. Every other section moved into Settings (see settingsGroups).
 * SECTIONS above is unchanged: ids, labels and Ctrl+K commands still
 * resolve. Reverting this nav = reverting the PR. */
export const NAV_ITEM_IDS: SectionId[] = [
  "chat",
  "inbox",
  "approvals",
  "browser-agent",
];
export const NAV_ITEMS: Section[] = NAV_ITEM_IDS.map(
  (id) => SECTIONS.find((s) => s.id === id) as Section,
);
