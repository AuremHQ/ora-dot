/* The 14 sidebar sections, in the brief's order, grouped for the
 * compact UI (Nov 2026). LIVE = exists in the app today.
 * APPROVED = design agreed, feature not built. PLANNED = asked for,
 * not built. TARGET = P2 target state, not built. Profile sits in
 * SYSTEM (its pane is still the PLANNED placeholder in App).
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
  | "profile";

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
  { id: "inbox", label: "Drop Inbox", status: "approved", group: "CORE" },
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
    label: "Scheduled Tasks",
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
  { id: "studio", label: "Media Studio", status: "planned", group: "STUDIO" },
  { id: "voice", label: "Voice", status: "planned", group: "STUDIO" },
  {
    id: "skills",
    label: "Skills & Plugins",
    status: "planned",
    group: "STUDIO",
  },
  // SYSTEM
  { id: "memory", label: "Memory", status: "live", group: "SYSTEM" },
  { id: "vault", label: "Vault", status: "planned", group: "SYSTEM" },
  { id: "devices", label: "Devices", status: "live", group: "SYSTEM" },
  { id: "profile", label: "Profile", status: "planned", group: "SYSTEM" },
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
