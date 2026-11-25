import { SECTIONS, STATUS_TAG, type SectionId } from "../sections";

/** Left navigation — the 14 sections in the brief's order, each with
 * its honest status tag. Approvals carries a pending-count badge so
 * a waiting approval is never missed.
 *
 * Collapsed (desktop only): icons-only — each section shows its
 * first letter in a tile, the status tags hide, and the Approvals
 * pending count stays visible as a small badge on its tile. The
 * toggle never removes a section or a badge; it only hides labels.
 * On small screens the sidebar is an overlay instead (see
 * styles.css) and the collapsed state does not apply. */
export default function Sidebar({
  section,
  onSelect,
  approvalsPending,
  ownerName,
  onOpenProfile,
  collapsed,
  onToggleCollapse,
}: {
  section: SectionId;
  onSelect: (id: SectionId) => void;
  approvalsPending: number;
  ownerName: string;
  onOpenProfile: () => void;
  collapsed: boolean;
  onToggleCollapse: () => void;
}) {
  return (
    <aside
      className={`side${collapsed ? " collapsed" : ""}`}
      aria-label="Main navigation"
    >
      <div className="side-head">
        <div className="brand" title="ORA Dot">
          {collapsed ? "O" : "ORA Dot"}
        </div>
        <button
          type="button"
          className="collapse-btn"
          onClick={onToggleCollapse}
          aria-label={collapsed ? "Expand sidebar" : "Collapse sidebar"}
          aria-expanded={!collapsed}
          title={collapsed ? "Expand sidebar" : "Collapse sidebar"}
        >
          {collapsed ? "»" : "«"}
        </button>
      </div>
      <nav className="nav" aria-label="Sections">
        {SECTIONS.map((s) => (
          <button
            key={s.id}
            type="button"
            className={section === s.id ? "active" : ""}
            aria-current={section === s.id ? "page" : undefined}
            aria-label={collapsed ? s.label : undefined}
            title={collapsed ? s.label : undefined}
            onClick={() => onSelect(s.id)}
          >
            <span className="nav-icon" aria-hidden="true">
              {s.label.charAt(0)}
            </span>
            <span className="nav-label">{s.label}</span>
            <span className="tags">
              {s.id === "approvals" && approvalsPending > 0 && (
                <span className="tag count">{approvalsPending}</span>
              )}
              <span className={`tag ${s.status === "live" ? "live" : s.status === "planned" ? "plan" : "build"}`}>
                {STATUS_TAG[s.status]}
              </span>
            </span>
          </button>
        ))}
      </nav>
      <div className="side-foot">
        <button
          type="button"
          onClick={onOpenProfile}
          aria-label={collapsed ? `Profile — ${ownerName || "Owner name"}` : undefined}
          title={collapsed ? ownerName || "Owner name" : undefined}
        >
          <span className="nav-icon" aria-hidden="true">
            {(ownerName || "O").charAt(0).toUpperCase()}
          </span>
          <span className="owner-name">{ownerName || "Owner name"}</span>
        </button>
        <small>Profile — PLANNED</small>
      </div>
    </aside>
  );
}
