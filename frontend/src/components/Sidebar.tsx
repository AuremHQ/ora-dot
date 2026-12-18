import { useState, type ReactNode } from "react";
import { NAV_ITEMS, STATUS_TAG, type SectionId } from "../sections";
import { clearBrowserCacheAndReload } from "../cacheClear";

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
  activeRuns = 0,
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
  /** Non-finished browser runs. The Browser entry shows only while
   * this is above 0 (or its section is open). It is last in the
   * list, so nothing above it moves when it appears. */
  activeRuns?: number;
  ownerName: string;
  collapsed: boolean;
  roster?: ReactNode;
}) {
  const [clearing, setClearing] = useState(false);
  return (
    <aside
      className={`side${collapsed ? " rail" : ""}`}
      aria-label="Main navigation"
    >
      {/* Teji 02:06: teddy logo press = cache clear + refresh.
          Only the browser cache is cleared, not chat/data/settings. */}
      <button
        type="button"
        className={`brand brand-cache-btn${clearing ? " brand-clearing" : ""}`}
        title="Cache clear + refresh"
        aria-label="Cache clear + refresh"
        aria-busy={clearing}
        onClick={() => {
          if (clearing) return;
          setClearing(true);
          void clearBrowserCacheAndReload();
        }}
      >
        {/* Teji's Dot logo — transparent background (2026-12-18
            14:59: the white-box PWA icon looked wrong in the
            sidebar); collapsed rail shows the logo alone. */}
        <img className="brand-logo" src="/logo-transparent.png" alt="" />
        {!collapsed && (
          <span>{clearing ? "Clearing cache…" : "ORA Dot"}</span>
        )}
      </button>
      {roster}
      <nav className="nav" aria-label="Sections">
        <div className="nav-group">
          {NAV_ITEMS.filter(
            (s) =>
              s.id !== "browser-agent" ||
              activeRuns > 0 ||
              section === "browser-agent",
          ).map((s) => {
            const count =
              s.id === "approvals"
                ? approvalsPending
                : s.id === "inbox"
                  ? inboxNew
                  : s.id === "browser-agent"
                    ? activeRuns
                    : 0;
            const label = s.id === "browser-agent" ? "Browser" : s.label;
            return (
              <button
                key={s.id}
                type="button"
                className={section === s.id ? "active" : ""}
                aria-current={section === s.id ? "page" : undefined}
                title={collapsed ? label : undefined}
                aria-label={label}
                onClick={() => onSelect(s.id)}
              >
                <span className="nav-icon" aria-hidden="true">
                  {label.charAt(0)}
                </span>
                {!collapsed && (
                  <>
                    <span className="nav-label">{label}</span>
                    <span className="tags">
                      {s.id === "approvals" && approvalsPending > 0 && (
                        <span className="tag count">{approvalsPending}</span>
                      )}
                      {s.id === "inbox" && inboxNew > 0 && (
                        <span className="tag count">{inboxNew}</span>
                      )}
                      {s.id === "browser-agent" && activeRuns > 0 && (
                        <span className="tag count">{activeRuns}</span>
                      )}
                      {s.id !== "browser-agent" && (
                        <span
                          className={`tag ${s.status === "live" ? "live" : s.status === "planned" ? "plan" : "build"}`}
                        >
                          {STATUS_TAG[s.status]}
                        </span>
                      )}
                    </span>
                  </>
                )}
                {collapsed && count > 0 && (
                  <span className="tag count rail-count">{count}</span>
                )}
              </button>
            );
          })}
        </div>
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
