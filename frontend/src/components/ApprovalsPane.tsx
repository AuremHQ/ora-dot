import { useState } from "react";
import { formatBytes, type Approval } from "../api/client";
import ApprovalCard, { displayApprovalWhat } from "./ApprovalCard";

/** Approvals — LIVE (Dot v2). The list comes from the server
 * (GET /api/approvals): pending cards first, then history. A delete
 * card shows its exact files and needs two confirmations; an approved
 * change shows its 24-hour Undo countdown (lane K, 4.7). Nothing here is a demo. */
export default function ApprovalsPane({
  approvals,
  loading,
  onApprove,
  onReject,
  onUndo,
}: {
  approvals: Approval[];
  loading: boolean;
  // P0: the credential checkbox value rides with the approval.
  onApprove: (id: number, credentialAuthorized: boolean) => void;
  onReject: (id: number) => void;
  onUndo: (id: number) => void;
}) {
  const [filter, setFilter] = useState<"all" | "pending" | "decided">("all");
  const waiting = approvals.filter(
    (a) => a.status === "pending" || a.status === "awaiting_second",
  );
  const history = approvals.filter(
    (a) => a.status !== "pending" && a.status !== "awaiting_second",
  );
  const showWaiting = filter !== "decided";
  const showHistory = filter !== "pending";
  return (
    <div className="section-inner">
      <h2>Approvals</h2>
      <p className="hint">
        Dot asks before it acts. You approve or reject; an approved action
        can be undone for 24 hours. Deletes need two confirmations.
      </p>
      {loading && <p className="hint">Loading…</p>}
      <div className="appr-filters" role="group" aria-label="Filter approvals">
        <button
          type="button"
          className={`appr-filter${filter === "all" ? " active" : ""}`}
          onClick={() => setFilter("all")}
        >
          All
        </button>
        <button
          type="button"
          className={`appr-filter${filter === "pending" ? " active" : ""}`}
          onClick={() => setFilter("pending")}
        >
          Pending
        </button>
        <button
          type="button"
          className={`appr-filter${filter === "decided" ? " active" : ""}`}
          onClick={() => setFilter("decided")}
        >
          Decided
        </button>
      </div>
      {showWaiting && waiting.length === 0 && !loading && (
        <div className="empty">No approvals waiting.</div>
      )}
      {showWaiting &&
        waiting.map((a) => (
          <ApprovalCard
            key={a.id}
            approval={a}
            onApprove={(credentialAuthorized) =>
              onApprove(a.id, credentialAuthorized)
            }
            onReject={() => onReject(a.id)}
            onUndo={() => onUndo(a.id)}
          />
        ))}
      {showHistory && (
        <>
          <h3 style={{ marginTop: 20, marginBottom: 8, fontSize: 15 }}>History</h3>
          {history.length === 0 ? (
            <p className="hint">No approved or rejected items yet.</p>
          ) : (
            history.map((a) => (
              <div key={a.id} className="card">
                <b>{displayApprovalWhat(a)}</b>
                <span className="badge proposed">{a.status}</span>
                {a.files && a.files.length > 0 && (
                  <small>
                    {a.files.length} file(s) · {formatBytes(a.total_bytes)}
                  </small>
                )}
              </div>
            ))
          )}
        </>
      )}
    </div>
  );
}
