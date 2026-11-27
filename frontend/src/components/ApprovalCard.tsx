import { useState } from "react";
import { formatBytes, type Approval } from "../api/client";

/** The real approval card — Permission Model v2 (2026-11-24),
 * restyled to the compact design system (Nov 2026): 3px amber left
 * bar (red for a delete), bold action line, collapsible Details.
 *
 * pending → Approve runs a change at once and opens a 60-second Undo
 * window (when the action can be undone). A delete needs TWO separate
 * confirmations: the first moves it to awaiting_second, the second
 * executes it. The card always names the EXACT action and the EXACT
 * files — never a vague "Dot wants to make changes". Deletes show
 * file names, count, and total size. `remaining` (seconds left in the
 * Undo window) is counted down by App, from the server's undo_until.
 *
 * DOM facts: the API folds the browser-observed element (visible
 * text / aria-label / tag) and page origin into `approval.what`
 * (see gates.describe_tool_call) — there is no separate `dom`
 * field on the approval. When the browser did NOT observe the
 * element, the API's `what` embeds the raw CSS selector instead —
 * this card rewrites that line in human words and never shows a raw
 * selector anywhere on the card, headline or Details. Details shows
 * tool + source only. No screenshot exists: the browser agent
 * captures none, so none is shown or faked. */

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
  helloRequired = false,
}: {
  approval: Approval;
  // P0: the caller gets the credential checkbox value — true only
  // when the user ticked "allow using my login for this step" on
  // this card. The model never sets it.
  onApprove: (credentialAuthorized: boolean) => void;
  onReject: () => void;
  onUndo: () => void;
  // Lane F: when Windows Hello is switched on for approvals, the
  // Approve button says so — the click pops the OS prompt first,
  // and only a passed check approves. The label is the only change;
  // the gate itself is enforced by the server.
  helloRequired?: boolean;
}) {
  // P0: credential authorisation lives on the card, not in the
  // model: unchecked by default, shown only for a browser_fill.
  const [allowCreds, setAllowCreds] = useState(false);
  const isBrowserTool =
    approval.tool === "browser_click" ||
    approval.tool === "browser_fill" ||
    approval.tool === "browser_download";
  const selectorUnverified = approval.what.includes("not observed");
  // A raw CSS selector is never shown on this card. When the browser
  // did not observe the element, the API's `what` embeds the selector
  // — render a human line instead. (Observed elements already get a
  // human `what` from the API, so this only rewrites the unverified
  // case. No screenshot exists to show: the browser agent captures
  // none.)
  const displayWhat =
    isBrowserTool && selectorUnverified
      ? approval.tool === "browser_fill"
        ? "Type into a field in the browser"
        : "Click an element in the browser"
      : approval.what;
  const tone = approval.kind === "delete" ? " approval-delete" : "";
  if (approval.status === "rejected") {
    return (
      <article className={`approval${tone}`} aria-label="Approval">
        <p style={{ margin: 0, fontSize: 14 }}>
          Rejected — nothing was saved.
        </p>
      </article>
    );
  }
  if (approval.status === "undone") {
    return (
      <article className={`approval${tone}`} aria-label="Approval">
        <p style={{ margin: 0, fontSize: 14 }}>
          Undone — the action was stopped before it was final.
        </p>
      </article>
    );
  }
  if (approval.status === "expired") {
    return (
      <article className={`approval${tone}`} aria-label="Approval">
        <p style={{ margin: 0, fontSize: 14 }}>
          Undo time is over — the action is final.
        </p>
      </article>
    );
  }
  if (approval.status === "executed") {
    if (approval.undoable && (approval.remaining ?? 0) > 0) {
      return (
        <article className={`approval${tone}`} aria-label="Approval">
          <h4>Approved</h4>
          <p className="approval-action">{displayWhat}</p>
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
      <article className={`approval${tone}`} aria-label="Approval">
        <h4>Approved — done</h4>
        <p className="approval-action">{displayWhat}</p>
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
      <article className={`approval${tone}`} aria-label="Approval">
        <div className="approval-head">
          <h4>Ek aur baar confirm karo — delete</h4>
          <span className="tag undo-tag">Cannot be undone</span>
        </div>
        <p className="approval-action">{displayWhat}</p>
        <p>
          <strong>Kyun:</strong> {approval.why}
        </p>
        <FileList approval={approval} />
        <p className="note">
          Pehli confirmation mil gayi. Pakka delete kar dun? Ye wapas nahi
          hoga.
        </p>
        <div className="actions">
          <button
            type="button"
            className="btn danger"
            onClick={() => onApprove(false)}
          >
            {helloRequired
              ? "Pakka delete kar do — Windows Hello (2 of 2)"
              : "Pakka delete kar do (2 of 2)"}
          </button>
          <button type="button" className="btn" onClick={onReject}>
            Cancel
          </button>
        </div>
      </article>
    );
  }
  return (
    <article className={`approval${tone}`} aria-label="Approval">
      <div className="approval-head">
        <h4>Dot ko approval chahiye</h4>
        <span className="tag undo-tag">
          {approval.kind === "delete"
            ? "Cannot be undone"
            : "60s Undo available"}
        </span>
      </div>
      <p className="approval-action">{displayWhat}</p>
      <p>
        <strong>Kyun:</strong> {approval.why}
      </p>
      <FileList approval={approval} />
      {isBrowserTool && (
        <details className="approval-details">
          <summary>Details</summary>
          <dl>
            <div>
              <dt>Tool</dt>
              <dd>{approval.tool}</dd>
            </div>
            <div>
              <dt>Source</dt>
              <dd>{approval.source}</dd>
            </div>
          </dl>
          {selectorUnverified ? (
            <p className="note">
              The browser did not observe this element, so Dot could
              not verify it on the page. No selector is shown here —
              approve only if you trust this step.
            </p>
          ) : (
            <p className="note">
              The action line names the element Dot observed (its visible
              text, aria-label, or tag) and the page it is on. A raw
              selector is never shown on this card.
            </p>
          )}
        </details>
      )}
      {approval.tool === "browser_fill" && (
        <label className="cred-check">
          <input
            type="checkbox"
            checked={allowCreds}
            onChange={(e) => setAllowCreds(e.target.checked)}
          />
          Allow using my login for this step (password / one-time code).
          Unchecked: the fill runs without credentials and a login
          field will be refused.
        </label>
      )}
      <div className="actions">
        <button
          type="button"
          className="btn primary"
          onClick={() => onApprove(allowCreds)}
        >
          {approval.kind === "delete"
            ? helloRequired
              ? "Confirm delete — Windows Hello (1 of 2)"
              : "Confirm delete (1 of 2)"
            : helloRequired
              ? "Approve with Windows Hello"
              : "Approve"}
        </button>
        <button type="button" className="btn" onClick={onReject}>
          Cancel
        </button>
      </div>
      {helloRequired && (
        <p className="note">
          Windows Hello is on for approvals: approving pops the
          fingerprint / PIN prompt first. If the check fails, nothing
          is approved.
        </p>
      )}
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
