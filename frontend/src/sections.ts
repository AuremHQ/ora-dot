/* The 14 sidebar sections, in the brief's order, with their honest
 * status. LIVE = exists in the app today. APPROVED = design agreed,
 * feature not built. PLANNED = asked for, not built. TARGET = P2
 * target state, not built. Activity opens the right panel; Profile
 * sits at the bottom of the sidebar. */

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

export interface Section {
  id: SectionId;
  label: string;
  status: SectionStatus;
}

export const SECTIONS: Section[] = [
  { id: "chat", label: "Chat", status: "live" },
  { id: "browser-agent", label: "Browser Agent", status: "live" },
  { id: "approvals", label: "Approvals", status: "live" },
  { id: "tasks", label: "Scheduled Tasks", status: "live" },
  { id: "documents", label: "Documents & Links", status: "live" },
  { id: "inbox", label: "Drop Inbox", status: "approved" },
  { id: "vault", label: "Vault", status: "planned" },
  { id: "memory", label: "Memory", status: "live" },
  { id: "notes", label: "Notes", status: "live" },
  { id: "devices", label: "Devices", status: "live" },
  { id: "sources", label: "Cited Sources", status: "target" },
  { id: "voice", label: "Voice", status: "planned" },
  { id: "activity", label: "Activity", status: "live" },
  { id: "studio", label: "Media Studio", status: "planned" },
  { id: "skills", label: "Skills & Plugins", status: "planned" },
];

export const STATUS_TAG: Record<SectionStatus, string> = {
  live: "LIVE",
  approved: "APPROVED",
  planned: "PLANNED",
  target: "TARGET",
};
