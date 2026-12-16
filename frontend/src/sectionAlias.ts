/* Sidebar v3 (Chunk 1): where every section LIVES after the compact
 * refactor, and where every OLD section id / anchor / URL must land.
 * One file, one map — the alias map (old id -> new home) and the
 * redirect rules (old URL forms -> a pane that opens today) are built
 * from the same table, so they can never drift apart.
 *
 * Nothing here changes the nav yet (Chunk 2b does). Until then every
 * old id still opens its own pane (`openAs`), and the new home is the
 * address it will have. MOVE-DON'T-DELETE: no old id may ever 404 —
 * an unknown id falls back to the chat, never to a blank page. */

import { INSPECTOR_TABS, SECTIONS, type SectionId } from "./sections";

/** Where a thing lives after the refactor. */
export type NewHome =
  | "chat"
  | "chat.card.browser"
  | "inbox"
  | "approvals"
  | "inspector.activity"
  | "inspector.sources"
  | "settings"
  | "settings.general"
  | "settings.automation"
  | "settings.automation.goals"
  | "settings.connections"
  | "settings.connections.vault"
  | "settings.connections.devices"
  | "settings.library.documents"
  | "settings.library.notes"
  | "settings.library.media"
  | "settings.library.plugins"
  | "settings.security"
  | "settings.security.memory"
  | "settings.bots"
  | "settings.voice";

/** Every old id (nav sections, inspector tabs, settings) -> new home.
 * Keys are the REAL ids from sections.ts (a test pins that). */
export const ALIAS_MAP: Record<string, NewHome> = {
  chat: "chat",
  "browser-agent": "chat.card.browser",
  tasks: "settings.automation",
  inbox: "inbox",
  approvals: "approvals",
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
  settings: "settings",
  // New names that never existed as old ids but are valid addresses.
  goals: "settings.automation.goals",
  bots: "settings.bots",
};

/** All homes the map may point at (a test checks the map stays inside). */
export const NEW_HOMES: readonly NewHome[] = Array.from(
  new Set(Object.values(ALIAS_MAP)),
);

/** What opens TODAY for an old id. Chunk 2b changes these values and
 * nothing else; until then an old id opens its own pane. */
const OPEN_AS: Record<string, SectionId> = {
  chat: "chat",
  "browser-agent": "browser-agent",
  tasks: "tasks",
  inbox: "inbox",
  approvals: "approvals",
  studio: "studio",
  vault: "vault",
  documents: "documents",
  notes: "notes",
  voice: "voice",
  skills: "skills",
  memory: "memory",
  connectors: "connectors",
  devices: "devices",
  permissions: "permissions",
  profile: "profile",
  sources: "chat",
  activity: "chat",
  settings: "settings",
  goals: "tasks",
  bots: "chat",
};

export interface Redirect {
  /** The old id that was asked for (normalised), or "" for a fallback. */
  legacyId: string;
  /** Its new home address. */
  home: NewHome;
  /** The pane App opens right now. */
  openAs: SectionId;
  /** Inspector tab to open alongside, if the old id was a tab. */
  inspectorTab?: "activity" | "sources";
  /** True when the id was unknown and we fell back to the chat. */
  fallback: boolean;
}

const SAFE_ID = /^[a-z][a-z0-9-]{0,40}$/;

/** Resolve one old id. Never throws, never returns null: unknown or
 * hostile input lands in the chat. Own-property lookup only, so
 * "__proto__" / "constructor" are unknown ids, not hits. */
export function resolveLegacy(raw: unknown): Redirect {
  const id = typeof raw === "string" ? raw.trim().toLowerCase() : "";
  if (
    SAFE_ID.test(id) &&
    Object.prototype.hasOwnProperty.call(ALIAS_MAP, id)
  ) {
    const home = ALIAS_MAP[id];
    const r: Redirect = {
      legacyId: id,
      home,
      openAs: OPEN_AS[id] ?? "chat",
      fallback: false,
    };
    if (id === "activity" || id === "sources") r.inspectorTab = id;
    return r;
  }
  return { legacyId: "", home: "chat", openAs: "chat", fallback: true };
}

/** Pull an old section id out of any old URL form: `#vault`,
 * `#/vault`, `#section=vault`, `?section=vault`, `?tab=vault`,
 * `/vault`. Returns null when the URL names no section at all (so a
 * normal load is left alone); an id that is present but unknown still
 * resolves, to the chat fallback. */
export function parseLegacyLocation(
  search: string,
  hash: string,
  pathname = "/",
): Redirect | null {
  const q = new URLSearchParams(search.startsWith("?") ? search : `?${search}`);
  const fromQuery = q.get("section") ?? q.get("tab") ?? q.get("pane");
  if (fromQuery) return resolveLegacy(fromQuery);
  const h = hash.replace(/^#\/?/, "");
  if (h) {
    const m = /^(?:section=)?([^/?&=]+)/.exec(h);
    if (m) return resolveLegacy(decodeSafe(m[1]));
  }
  const p = pathname.replace(/^\/+|\/+$/g, "");
  if (p && !p.includes("/") && p !== "index.html") {
    const r = resolveLegacy(decodeSafe(p));
    // A path is only a redirect when it names a real old id; any other
    // path (assets, api) is left to the server.
    return r.fallback ? null : r;
  }
  return null;
}

function decodeSafe(s: string): string {
  try {
    return decodeURIComponent(s);
  } catch {
    return "";
  }
}

/** Every old id that must keep working: the real nav sections, the
 * inspector tabs and settings. */
export function allLegacyIds(): string[] {
  return [
    ...SECTIONS.map((s) => s.id as string),
    ...INSPECTOR_TABS.map((t) => t.id as string),
    "settings",
  ];
}
