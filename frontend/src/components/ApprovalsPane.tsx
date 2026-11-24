import ApprovalCard, { type ApprovalDemo } from "./ApprovalCard";

/** Approvals — PLANNED, not built. The screen is fully designed, but
 * the card carries its honest label and nothing here saves or sends
 * anything. One demo request shows the whole flow: pending →
 * approved → Undo countdown → expired. */
export default function ApprovalsPane({
  demo,
  onApprove,
  onReject,
  onUndo,
}: {
  demo: ApprovalDemo | null;
  onApprove: () => void;
  onReject: () => void;
  onUndo: () => void;
}) {
  return (
    <div className="section-inner">
      <h2>Approvals</h2>
      <p className="hint">
        Dot asks before it acts. You approve or reject; an approved action
        can be undone for 1 minute.
      </p>
      <div className="planned-note">
        <b>PLANNED — design preview.</b> Approvals are not built yet. This
        screen shows how they will work. Nothing here is saved or sent.
      </div>
      {!demo || demo.status === "rejected" || demo.status === "undone" || demo.status === "expired" ? (
        <div className="empty">
          {demo ? (
            <>
              No approvals waiting. The last request was {demo.status}.
            </>
          ) : (
            <>No approvals waiting.</>
          )}
        </div>
      ) : null}
      {demo && (
        <ApprovalCard
          demo={demo}
          onApprove={onApprove}
          onReject={onReject}
          onUndo={onUndo}
        />
      )}
      <h3 style={{ marginTop: 20, marginBottom: 8, fontSize: 15 }}>History</h3>
      {demo && demo.status !== "pending" ? (
        <div className="card">
          <b>{demo.what}</b>
          <span className="badge proposed">{demo.status}</span>
        </div>
      ) : (
        <p className="hint">No approved or rejected items yet.</p>
      )}
    </div>
  );
}
