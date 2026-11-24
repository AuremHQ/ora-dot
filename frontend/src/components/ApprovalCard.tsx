import { formatBytes, type Approval } from "../api/client";

/** The real approval card — Permission Model v2 (2026-11-24).
 *
 * pending → Approve runs a change at once and opens a 60-second Undo
 * window (when the action can be undone). A delete needs TWO separate
 * confirmations: the first moves it to awaiting_second, the second
 * executes it. The card always names the EXACT action and the EXACT
 * files — never a vague "Dot wants to make changes". Deletes show
 * file names, count, and total size. `remaining` (seconds left in the
 * Undo window) is counted down by App, from the server's undo_until. */

export type ApprovalStatus = Approval["status"];

export function formatCountdown(seconds: number): string {
  const s = Math.max(0, seconds);
  return `00:${String(s).padStart(2, "0")}`;
}

export default function ApprovalCard({
  approval,
  onApprove,
  onReject,
  onUndo,
}: {
  approval: Approval;
  onApprove: () => void;
  onReject: () => void;
  onUndo: () => void;
}) {
  if (approval.status === "rejected") {
    return (
      <article className="approval" aria-label="Approval">
        <p style={{ margin: 0, fontSize: 14 }}>
          Rejected — nothing was saved.
        </p>
      </article>
    );
  }
  if (approval.status === "undone") {
    return (
      <article className="approval" aria-label="Approval">
        <p style={{ margin: 0, fontSize: 14 }}>
          Undone — the action was stopped before it was final.
        </p>
      </article>
    );
  }
  if (approval.status === "expired") {
    return (
      <article className="approval" aria-label="Approval">
        <p style={{ margin: 0, fontSize: 14 }}>
          Undo time is over — the action is final.
        </p>
      </article>
    );
  }
  if (approval.status === "executed") {
    if (approval.undoable && (approval.remaining ?? 0) > 0) {
      return (
        <article className="approval" aria-label="Approval">
          <h4>Approved</h4>
          <p>{approval.what}</p>
          <div className="actions">
            <button type="button" className="btn" onClick={onUndo}>
              Undo
            </button>
          </div>
          <p className="note">
            Undo ke liye bacha samay:{" "}
            <span className="countdown">
              {formatCountdown(approval.remaining ?? 0)}
            </span>
          </p>
        </article>
      );
    }
    return (
      <article className="approval" aria-label="Approval">
        <h4>Approved — done</h4>
        <p>{approval.what}</p>
        <p className="note">
          {approval.undoable
            ? "Undo time is over — the action is final."
            : "This action cannot be undone (deletes, shell, and browser/GUI actions have no Undo)."}
        </p>
      </article>
    );
  }
  if (approval.status === "awaiting_second") {
    return (
      <article className="approval" aria-label="Approval">
        <h4>Ek aur baar confirm karo — delete</h4>
        <p>
          <strong>Kya:</strong> {approval.what}
        </p>
        <p>
          <strong>Kyun:</strong> {approval.why}
        </p>
        <FileList approval={approval} />
        <p className="note">
          Pehli confirmation mil gayi. Pakka delete kar dun? Ye wapas nahi
          hoga.
        </p>
        <div className="actions">
          <button type="button" className="btn danger" onClick={onApprove}>
            Pakka delete kar do (2 of 2)
          </button>
          <button type="button" className="btn" onClick={onReject}>
            Reject
          </button>
        </div>
      </article>
    );
  }
  return (
    <article className="approval" aria-label="Approval">
      <h4>Dot ko approval chahiye</h4>
      <p>
        <strong>Kya:</strong> {approval.what}
      </p>
      <p>
        <strong>Kyun:</strong> {approval.why}
      </p>
      <FileList approval={approval} />
      <div className="actions">
        <button type="button" className="btn primary" onClick={onApprove}>
          {approval.kind === "delete"
            ? "Confirm delete (1 of 2)"
            : "Approve"}
        </button>
        <button type="button" className="btn" onClick={onReject}>
          Reject
        </button>
      </div>
      <p className="note">
        {approval.kind === "delete"
          ? "Delete ke liye do baar confirm karna hoga. Ye wapas nahi hoga."
          : "Approve ke baad 1 minute tak Undo milega. Countdown tabhi shuru hoga."}
      </p>
    </article>
  );
}

function FileList({ approval }: { approval: Approval }) {
  if (!approval.files || approval.files.length === 0) return null;
  return (
    <div>
      <p>
        <strong>Kya chhuega:</strong> {approval.files.length} file(s) ·{" "}
        {formatBytes(approval.total_bytes)}
      </p>
      <ul style={{ margin: "4px 0", paddingLeft: 18, fontSize: 13 }}>
        {approval.files.map((f) => (
          <li key={f.path}>
            {f.path} — {formatBytes(f.size_bytes)}
            {f.exists ? "" : " (not present)"}
          </li>
        ))}
      </ul>
    </div>
  );
}
