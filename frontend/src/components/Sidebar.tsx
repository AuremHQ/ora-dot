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
 * (App owns the open state + backdrop). */
export default function Sidebar({
  section,
  onSelect,
  approvalsPending,
  inboxNew,
  ownerName,
  collapsed,
  onToggleCollapse,
}: {
  section: SectionId;
  onSelect: (id: SectionId) => void;
  approvalsPending: number;
  inboxNew: number;
  ownerName: string;
  collapsed: boolean;
  onToggleCollapse: () => void;
}) {
  return (
    <aside
      className={`side${collapsed ? " rail" : ""}`}
      aria-label="Main navigation"
    >
      <div className="brand">{collapsed ? "D" : "ORA Dot"}</div>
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
          className="collapse-btn"
          onClick={onToggleCollapse}
          aria-label={collapsed ? "Expand sidebar" : "Collapse sidebar"}
          title={
            collapsed
              ? "Expand sidebar (Ctrl+B)"
              : "Collapse sidebar (Ctrl+B)"
          }
        >
          {collapsed ? "»" : "« Collapse"}
        </button>
        {!collapsed && <small>{ownerName || "Owner name"}</small>}
      </div>
    </aside>
  );
}
