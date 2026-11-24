import type { AuditEvent } from "../api/client";

/** Right Activity panel — the audit log as an owner record, in plain
 * words, not a debug console. Collapsible; closed on small screens. */
export default function ActivityPanel({
  audit,
  approvalsPending,
  onClose,
}: {
  audit: AuditEvent[];
  approvalsPending: number;
  onClose: () => void;
}) {
  const reads = audit.filter((e) => e.kind === "chat" || e.kind === "skill").length;
  return (
    <aside className="activity" aria-label="Activity">
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
        <h3>Activity</h3>
        <button type="button" className="icon-btn" onClick={onClose} aria-label="Close activity panel">
          ✕
        </button>
      </div>
      <div className="counts">
        <div>
          <b>{audit.length}</b>Actions logged
        </div>
        <div>
          <b>{reads}</b>Answers
        </div>
        <div>
          <b>{approvalsPending}</b>Approvals baki
        </div>
      </div>
      {audit.length === 0 && <p className="hint">No actions yet.</p>}
      {audit.map((e) => (
        <div key={e.id} className="ev">
          <span className={`badge ${e.status === "ok" ? "ok" : e.status === "failed" ? "failed" : "proposed"}`}>
            {e.status}
          </span>
          <b>
            {e.kind}/{e.action}
          </b>
          <small>{e.target}</small>
          <span className="time">
            {new Date(e.ts).toLocaleTimeString()} · {e.duration_ms}ms
          </span>
          {e.detail && <pre className="detail">{e.detail}</pre>}
        </div>
      ))}
    </aside>
  );
}
