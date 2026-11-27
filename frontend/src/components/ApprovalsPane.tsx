import { formatBytes, type Approval } from "../api/client";
import ApprovalCard from "./ApprovalCard";

/** Approvals — LIVE (Dot v2). The list comes from the server
 * (GET /api/approvals): pending cards first, then history. A delete
 * card shows its exact files and needs two confirmations; an approved
 * change shows its 60-second Undo countdown. Nothing here is a demo. */
export default function ApprovalsPane({
  approvals,
  loading,
  onApprove,
  onReject,
  onUndo,
  helloRequired = false,
}: {
  approvals: Approval[];
  loading: boolean;
  // P0: the credential checkbox value rides with the approval.
  onApprove: (id: number, credentialAuthorized: boolean) => void;
  onReject: (id: number) => void;
  onUndo: (id: number) => void;
  // Lane F: when Windows Hello is on for approvals, the card says so.
  helloRequired?: boolean;
}) {
  const waiting = approvals.filter(
    (a) => a.status === "pending" || a.status === "awaiting_second",
  );
  const history = approvals.filter(
    (a) => a.status !== "pending" && a.status !== "awaiting_second",
  );
  return (
    <div className="section-inner">
      <h2>Approvals</h2>
      <p className="hint">
        Dot asks before it acts. You approve or reject; an approved action
        can be undone for 1 minute. Deletes need two confirmations.
      </p>
      {loading && <p className="hint">Loading…</p>}
      {waiting.length === 0 && !loading && (
        <div className="empty">No approvals waiting.</div>
      )}
      {waiting.map((a) => (
        <ApprovalCard
          key={a.id}
          approval={a}
          onApprove={(credentialAuthorized) =>
            onApprove(a.id, credentialAuthorized)
          }
          onReject={() => onReject(a.id)}
          onUndo={() => onUndo(a.id)}
          helloRequired={helloRequired}
        />
      ))}
      <h3 style={{ marginTop: 20, marginBottom: 8, fontSize: 15 }}>History</h3>
      {history.length === 0 ? (
        <p className="hint">No approved or rejected items yet.</p>
      ) : (
        history.map((a) => (
          <div key={a.id} className="card">
            <b>{a.what}</b>
            <span className="badge proposed">{a.status}</span>
            {a.files && a.files.length > 0 && (
              <small>
                {a.files.length} file(s) · {formatBytes(a.total_bytes)}
              </small>
            )}
          </div>
        ))
      )}
    </div>
  );
}
