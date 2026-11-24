/** The approval flow — pending → approved with a 60-second Undo →
 * expired / undone / rejected. This is a DESIGN PREVIEW: Approvals
 * are PLANNED, not built. Nothing here saves, sends or changes
 * anything — the card only shows the flow, with the label on it. */

export type ApprovalStatus =
  | "pending"
  | "approved"
  | "rejected"
  | "undone"
  | "expired";

export interface ApprovalDemo {
  id: string;
  what: string;
  why: string;
  touches: string;
  status: ApprovalStatus;
  remaining: number; // seconds left in the undo window
}

export function formatCountdown(seconds: number): string {
  const s = Math.max(0, seconds);
  return `00:${String(s).padStart(2, "0")}`;
}

export default function ApprovalCard({
  demo,
  onApprove,
  onReject,
  onUndo,
}: {
  demo: ApprovalDemo;
  onApprove: () => void;
  onReject: () => void;
  onUndo: () => void;
}) {
  if (demo.status === "rejected") {
    return (
      <article className="approval" aria-label="Approval">
        <p style={{ margin: 0, fontSize: 14 }}>
          Rejected — nothing was saved. (Design preview)
        </p>
      </article>
    );
  }
  if (demo.status === "undone") {
    return (
      <article className="approval" aria-label="Approval">
        <p style={{ margin: 0, fontSize: 14 }}>
          Undone — the action was stopped before it was final. (Design preview)
        </p>
      </article>
    );
  }
  if (demo.status === "expired") {
    return (
      <article className="approval" aria-label="Approval">
        <p style={{ margin: 0, fontSize: 14 }}>
          Undo time is over — the action is final. (Design preview)
        </p>
      </article>
    );
  }
  if (demo.status === "approved") {
    return (
      <article className="approval" aria-label="Approval">
        <h4>
          Approved <span className="tag plan" style={{ marginLeft: 6 }}>PLANNED — not built</span>
        </h4>
        <p>{demo.what}</p>
        <div className="actions">
          <button type="button" className="btn" onClick={onUndo}>
            Undo
          </button>
        </div>
        <p className="note">
          Undo ke liye bacha samay:{" "}
          <span className="countdown">{formatCountdown(demo.remaining)}</span>
        </p>
      </article>
    );
  }
  return (
    <article className="approval" aria-label="Approval">
      <h4>
        Dot ko approval chahiye{" "}
        <span className="tag plan" style={{ marginLeft: 6 }}>PLANNED — not built</span>
      </h4>
      <p>
        <strong>Kya:</strong> {demo.what}
      </p>
      <p>
        <strong>Kyun:</strong> {demo.why}
      </p>
      <p>
        <strong>Kya chhuega:</strong> {demo.touches}
      </p>
      <div className="actions">
        <button type="button" className="btn primary" onClick={onApprove}>
          Approve
        </button>
        <button type="button" className="btn" onClick={onReject}>
          Reject
        </button>
      </div>
      <p className="note">
        Approve ke baad 1 minute tak Undo milega. Countdown tabhi shuru hoga.
      </p>
    </article>
  );
}
