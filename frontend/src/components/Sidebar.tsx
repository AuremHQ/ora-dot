import { SECTIONS, STATUS_TAG, type SectionId } from "../sections";

/** Left navigation — the 14 sections in the brief's order, each with
 * its honest status tag. Approvals carries a pending-count badge so
 * a waiting approval is never missed; Drop Inbox carries a new-arrival
 * badge the same way. */
export default function Sidebar({
  section,
  onSelect,
  approvalsPending,
  inboxNew,
  ownerName,
  onOpenProfile,
}: {
  section: SectionId;
  onSelect: (id: SectionId) => void;
  approvalsPending: number;
  inboxNew: number;
  ownerName: string;
  onOpenProfile: () => void;
}) {
  return (
    <aside className="side" aria-label="Main navigation">
      <div className="brand">ORA Dot</div>
      <nav className="nav" aria-label="Sections">
        {SECTIONS.map((s) => (
          <button
            key={s.id}
            type="button"
            className={section === s.id ? "active" : ""}
            aria-current={section === s.id ? "page" : undefined}
            onClick={() => onSelect(s.id)}
          >
            <span className="nav-label">{s.label}</span>
            <span className="tags">
              {s.id === "approvals" && approvalsPending > 0 && (
                <span className="tag count">{approvalsPending}</span>
              )}
              {s.id === "inbox" && inboxNew > 0 && (
                <span className="tag count">{inboxNew}</span>
              )}
              <span className={`tag ${s.status === "live" ? "live" : s.status === "planned" ? "plan" : "build"}`}>
                {STATUS_TAG[s.status]}
              </span>
            </span>
          </button>
        ))}
      </nav>
      <div className="side-foot">
        <button type="button" onClick={onOpenProfile}>
          {ownerName || "Owner name"}
        </button>
        <small>Profile — PLANNED</small>
      </div>
    </aside>
  );
}
