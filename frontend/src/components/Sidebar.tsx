import type { ReactNode } from "react";
import {
  SECTION_GROUPS,
  SECTIONS,
  STATUS_TAG,
  type SectionId,
} from "../sections";

/** Left navigation — the 14 sections in the brief's order, in 4
 * groups. Expanded it is a 224px sidebar; collapsed it is a 60px
 * icon rail (initial tile + hover tooltip, approvals count kept as
 * an amber badge on the rail so a waiting approval is never missed;
 * Drop Inbox carries a new-arrival badge the same way).
 * Below 768px the same element becomes a 260px slide-over drawer
 * (App owns the open state + backdrop). The collapse toggle lives in
 * the top bar (App), not in the sidebar foot.
 * Phase 1 (bot roster): the roster sits above the sections nav —
 * the bots are the first thing in the sidebar, not a settings page
 * nobody opens. App passes it as a node so the sidebar stays dumb
 * about bot state. */
export default function Sidebar({
  section,
  onSelect,
  onOpenSettings,
  approvalsPending,
  inboxNew,
  ownerName,
  collapsed,
  roster,
}: {
  section: SectionId;
  onSelect: (id: SectionId) => void;
  /** Settings opens from the gear at the bottom (spec 12), not a
   * nav row — it is a section, but it is not in SECTIONS. */
  onOpenSettings: () => void;
  approvalsPending: number;
  inboxNew: number;
  ownerName: string;
  collapsed: boolean;
  roster?: ReactNode;
}) {
  return (
    <aside
      className={`side${collapsed ? " rail" : ""}`}
      aria-label="Main navigation"
    >
      <div className="brand">{collapsed ? "D" : "ORA Dot"}</div>
      {roster}
      <nav className="nav" aria-label="Sections">
        {SECTION_GROUPS.map((g) => (
          <div key={g} className="nav-group">
            {!collapsed && <div className="nav-group-label">{g}</div>}
            {SECTIONS.filter((s) => s.group === g).map((s) => (
              <button
                key={s.id}
                type="button"
                className={section === s.id ? "active" : ""}
                aria-current={section === s.id ? "page" : undefined}
                title={collapsed ? s.label : undefined}
                aria-label={s.label}
                onClick={() => onSelect(s.id)}
              >
                <span className="nav-icon" aria-hidden="true">
                  {s.label.charAt(0)}
                </span>
                {!collapsed && (
                  <>
                    <span className="nav-label">{s.label}</span>
                    <span className="tags">
                      {s.id === "approvals" && approvalsPending > 0 && (
                        <span className="tag count">{approvalsPending}</span>
                      )}
                      {s.id === "inbox" && inboxNew > 0 && (
                        <span className="tag count">{inboxNew}</span>
                      )}
                      <span
                        className={`tag ${s.status === "live" ? "live" : s.status === "planned" ? "plan" : "build"}`}
                      >
                        {STATUS_TAG[s.status]}
                      </span>
                    </span>
                  </>
                )}
                {collapsed &&
                  s.id === "approvals" &&
                  approvalsPending > 0 && (
                    <span className="tag count rail-count">
                      {approvalsPending}
                    </span>
                  )}
                {collapsed && s.id === "inbox" && inboxNew > 0 && (
                  <span className="tag count rail-count">{inboxNew}</span>
                )}
              </button>
            ))}
          </div>
        ))}
      </nav>
      <div className="side-foot">
        <button
          type="button"
          className={`settings-btn${section === "settings" ? " active" : ""}`}
          onClick={onOpenSettings}
          aria-label="Settings"
          title={collapsed ? "Settings" : undefined}
          aria-current={section === "settings" ? "page" : undefined}
        >
          <span className="nav-icon" aria-hidden="true">
            ⚙
          </span>
          {!collapsed && <span className="nav-label">Settings</span>}
        </button>
        {!collapsed && <small>{ownerName || "Owner name"}</small>}
      </div>
    </aside>
  );
}
