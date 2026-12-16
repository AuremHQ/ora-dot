import { useEffect, useState } from "react";
import { api, type Approval, type StandingGrant } from "../api/client";
import ApprovalCard from "./ApprovalCard";
import EmptyState from "./EmptyState";

/** Approvals — LIVE (Dot v2). The list comes from the server
 * (GET /api/approvals): pending cards first, then history. A delete
 * card shows its exact files and needs two confirmations; an approved
 * change shows its 24-hour Undo countdown (lane K, 4.7). Nothing here is a demo.
 *
 * Standing grants ("don't ask this kind again", spec 1) are listed
 * below with a Revoke button each: a grant covers one exact tool +
 * target, never deletes, and revoking it makes that action ask for
 * approval again. */
export default function ApprovalsPane({
  approvals,
  loading,
  loadError,
  onRetryApprovals,
  onApprove,
  onReject,
  onUndo,
  helloRequired = false,
  onSeeInChat,
}: {
  approvals: Approval[];
  loading: boolean;
  /** The last load failed — the pane shows the error empty (Retry),
   * never a bare "nothing waiting". */
  loadError: string;
  onRetryApprovals: () => void;
  // P0: the credential checkbox value rides with the approval.
  // Approve/reject report success (Approve button fix, Nov 2026):
  // the card turns amber instantly on tap and reverts if the call
  // reports failure, so the handlers must return a boolean.
  onApprove: (
    id: number,
    credentialAuthorized: boolean,
    dontAskAgain?: boolean,
  ) => Promise<boolean>;
  onReject: (id: number, reason?: string) => Promise<boolean>;
  onUndo: (id: number) => void;
  // Lane F: when Windows Hello is on for approvals, the card says so.
  helloRequired?: boolean;
  // AR-5: open the chat a decided card came from.
  onSeeInChat?: (conversationId: string) => void;
}) {
  const [grants, setGrants] = useState<StandingGrant[]>([]);
  const [grantsError, setGrantsError] = useState("");
  useEffect(() => {
    api.approvals
      .grants()
      .then((r) => setGrants(r.grants))
      .catch(() => setGrantsError("Could not load standing grants."));
  }, []);
  async function revokeGrant(grant: StandingGrant) {
    try {
      const r = await api.approvals.revokeGrant(grant.tool, grant.target);
      if (!r.ok) {
        setGrantsError(r.error || "Could not revoke the grant.");
        return;
      }
      setGrants((prev) =>
        prev.filter(
          (g) => !(g.tool === grant.tool && g.target === grant.target),
        ),
      );
    } catch (e) {
      setGrantsError(String(e));
    }
  }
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
      {loadError && !loading && (
        <EmptyState
          kind="error"
          title="Couldn’t load approvals."
          body={`The list failed to load (${loadError}). Nothing was decided — try again.`}
          onRetry={onRetryApprovals}
        />
      )}
      {showWaiting && !loadError && waiting.length === 0 && !loading && (
        <EmptyState
          kind="cleared"
          title="No approvals waiting."
          body="Dot asks here when it needs you — nothing is waiting right now."
        />

      )}
      {showWaiting &&
        waiting.map((a) => (
          <ApprovalCard
            key={a.id}
            approval={a}
            onApprove={(credentialAuthorized, dontAskAgain) =>
              onApprove(a.id, credentialAuthorized, dontAskAgain)
            }
            onReject={(reason) => onReject(a.id, reason)}
            onUndo={() => onUndo(a.id)}
            helloRequired={helloRequired}
          />
        ))}
      <h3 style={{ marginTop: 20, marginBottom: 8, fontSize: 15 }}>
        Don&apos;t ask again
      </h3>
      {grantsError && <p className="error">{grantsError}</p>}
      {grants.length === 0 ? (
        <p className="hint">
          No standing grants — Dot asks before every change. A grant is
          created only when you tap &ldquo;Approve + don&apos;t ask this
          kind again&rdquo; on a card, and it covers one exact file,
          document, or note — never deletes.
        </p>
      ) : (
        grants.map((g) => (
          <div key={`${g.tool}:${g.target}`} className="card">
            <b>{g.label}</b>
            <small>
              {g.tool} · {g.target}
            </small>
            <div className="actions">
              <button
                type="button"
                className="btn"
                onClick={() => revokeGrant(g)}
              >
                Revoke — ask again
              </button>
            </div>
          </div>
        ))
      )}
      {showHistory && (
        <>
          <h3 style={{ marginTop: 20, marginBottom: 8, fontSize: 15 }}>History</h3>
          {history.length === 0 ? (
            <p className="hint">No approved or rejected items yet.</p>
          ) : (
            history.map((a) => (
              <ApprovalCard
                key={a.id}
                approval={a}
                onApprove={(credentialAuthorized, dontAskAgain) =>
                  onApprove(a.id, credentialAuthorized, dontAskAgain)
                }
                onReject={(reason) => onReject(a.id, reason)}
                onUndo={() => onUndo(a.id)}
                helloRequired={helloRequired}
                onSeeInChat={onSeeInChat}
              />
            ))
          )}
        </>
      )}
    </div>
  );
}
