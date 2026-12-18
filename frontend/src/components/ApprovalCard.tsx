import { useEffect, useRef, useState } from "react";
import {
  formatBytes,
  type Approval,
  type ApprovalDiff,
  type ApprovalResult,
} from "../api/client";

/** The real approval card — Permission Model v2 (2026-11-24),
 * restyled to the compact design system (Nov 2026): 3px amber left
 * bar (red for a delete), bold action line, collapsible Details.
 *
 * Spec 1 (in-thread card): the card renders inline at the turn that
 * triggered it (App.tsx); the bottom dock is only the fallback for
 * approvals arriving in another section. One card, one decision.
 * The TITLE is the action itself ("Write notes.txt (42 bytes)"),
 * never "Are you sure?". Scope is on the card; details sit behind
 * Details. Buttons: Approve / Approve + don't ask this kind /
 * Deny with reason. After the decision the card collapses to one
 * line + Undo if reversible.
 *
 * THE INPUT GUARD (the dangerous failure): ChatGPT Desktop steals
 * focus for approval cards and auto-focuses Approve, so a keystroke
 * already in progress can authorise an action. Dot never does that:
 * this card NEVER steals focus and NEVER auto-focuses Approve (no
 * autoFocus anywhere, no focus call on mount), and every Approve
 * activation inside INPUT_GUARD_MS of the card appearing is ignored
 * — a keystroke in flight cannot land on Approve. The guard is
 * per-approval-id: polling refreshes the same card without
 * re-arming it, a new approval re-arms it.
 *
 * G47 — focus trap + Esc: once the user Tabs INTO the card, Tab
 * cycles inside it (the trap only engages after focus is already
 * in the card — it never pulls focus in). Esc leaves the card and
 * returns focus to the composer (App's onEscape); it never
 * approves, denies, or dismisses the decision itself.
 *
 * Spec 19 — diff / edit review: every file write shows a unified
 * diff (summary line on the card, full diff behind Details) and
 * the decided card keeps the diff as its receipt. Per-file accept
 * for multi-file edits falls out of the design: each write_file
 * call is its own approval, so each file gets its own card and its
 * own Approve — there is no accept-everything button at all.
 *
 * pending → Approve runs a change at once and opens a 24-hour Undo
 * window (lane K, 4.7 — the old 60-second window was too short to be
 * useful; the snapshot lives in the database, so it survives a
 * restart). A delete needs TWO separate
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

/** Milliseconds after a card appears during which Approve cannot
 * fire — a keystroke already in progress must not authorise an
 * action. Exported for the frontend tests. */
export const INPUT_GUARD_MS = 300;

export type ApprovalStatus = Approval["status"];

export function formatCountdown(seconds: number): string {
  const s = Math.max(0, Math.floor(seconds));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const sec = s % 60;
  const mm = String(m).padStart(2, "0");
  const ss = String(sec).padStart(2, "0");
  return h > 0 ? `${h}:${mm}:${ss}` : `${mm}:${ss}`;
}

/** The file a diff is about: write_file → path; saves → title. */
function diffTarget(approval: Approval): string {
  if (approval.tool === "write_file") return String(approval.args.path ?? "");
  return String(
    approval.args.title ?? approval.args.path ?? approval.tool,
  );
}

function DiffView({ diff, target }: { diff: ApprovalDiff; target: string }) {
  const lines = diff.text.split("\n");
  return (
    <details className="approval-details">
      <summary>
        See changes (+{diff.added} −{diff.removed}
        {diff.truncated
          ? ` · ${diff.total_lines} lines, showing first ${lines.length}`
          : ""}
        )
      </summary>
      <pre className="diff-view" aria-label={`Changes for ${target}`}>
        {lines.map((line, i) => (
          <span
            key={i}
            className={
              line.startsWith("+") && !line.startsWith("+++")
                ? "diff-add"
                : line.startsWith("-") && !line.startsWith("---")
                  ? "diff-del"
                  : line.startsWith("@@")
                    ? "diff-hunk"
                    : undefined
            }
          >
            {line}
            {"\n"}
          </span>
        ))}
      </pre>
    </details>
  );
}
/** Human line for an approval — a raw CSS selector is never shown.
 * When the browser did not observe the element, the API's `what`
 * embeds the selector — render a human line instead. (Observed
 * elements already get a human `what` from the API, so this only
 * rewrites the unverified case.) Used by the card; the Approvals
 * pane History renders the card itself, so the human line is never
 * bypassed there either. */
export function displayApprovalWhat(approval: Approval): string {
  const isBrowserTool =
    approval.tool === "browser_click" ||
    approval.tool === "browser_fill" ||
    approval.tool === "browser_download";
  const selectorUnverified = approval.what.includes("not observed");
  if (isBrowserTool && selectorUnverified) {
    return approval.tool === "browser_fill"
      ? "Type into a field in the browser"
      : "Click an element in the browser";
  }
  return approval.what;
}

/** Short line for the banner: the card's full `what` (with the
 * numbered chain steps) used to repeat in the banner (approval
 * #133) — only the first line, capped. The card still shows the
 * full what as it is. Cap 72 (Teji 2026-12-18 18:20: banner
 * chhota, ek line — pehle 110 par bhi lamba lagta tha). */
export function bannerWhat(approval: Approval): string {
  const first = displayApprovalWhat(approval).split(/\r?\n/)[0].trim();
  return first.length > 72 ? `${first.slice(0, 69)}...` : first;
}

/** AR-5: one plain line from a recorded result — the error when it
 * failed, else the first line of what it printed. Text only, cut to 120
 * characters; the server already masked secrets. Raw shell error
 * ("'head' is not recognized...") never reaches the screen — a
 * clear meaning goes instead (approval #133). */
export function resultLine(approval: Approval): string {
  const r = approval.result;
  if (!r || typeof r !== "object") return "";
  const pick = (v: unknown) =>
    typeof v === "string" && v.trim() ? v.trim().split(/\r?\n/)[0] : "";
  let line =
    approval.result_ok === false
      ? pick(r.error) || pick(r.stderr) || pick(r.output) || pick(r.message)
      : pick(r.stdout) || pick(r.message) || pick(r.path);
  if (
    /is not recognized as an internal or external command/i.test(line) ||
    /is not recognized as the name of a cmdlet/i.test(line) ||
    /ParserError|ExpectedExpression|An expression was expected after/i.test(
      line,
    )
  ) {
    line =
      "the command did not run on Windows — Dot needs to rewrite it for PowerShell";
  }
  return line.length > 120 ? `${line.slice(0, 117)}...` : line;
}

/** AR-5: what to tell the user after an Approve click. Success is
 * said ONLY when the action ran ok; a run that failed is an error with
 * its reason; a click on a card that is already decided is plain info
 * (the server never runs it twice). */
export function approveOutcome(res: ApprovalResult): {
  kind: "success" | "error" | "info";
  text: string;
} {
  if (!res.ok || !res.approval) {
    const err = res.error || "Could not approve.";
    const done = /already (executed|rejected|undone|expired)/i.exec(err);
    if (done) {
      const word = done[1].toLowerCase();
      return {
        kind: "info",
        text: `Already ${word} — it was not run again.`,
      };
    }
    return { kind: "error", text: err };
  }
  const next = res.approval;
  if (next.status !== "executed") {
    return { kind: "info", text: res.note || "" };
  }
  if (next.result_ok === false) {
    const why = resultLine(next);
    return {
      kind: "error",
      text: `Approved, but it failed — ${bannerWhat(next)}${
        why ? ` · ${why}` : ""
      }`,
    };
  }
  return {
    kind: "success",
    text: `✓ Successfully done — ${bannerWhat(next)}`,
  };
}

export default function ApprovalCard({
  approval,
  onApprove,
  onReject,
  onUndo,
  helloRequired = false,
  onEscape,
  browserAgentRunId,
  onSaveSecret,
  onSeeInChat,
}: {
  approval: Approval;
  // AR-5: opens the chat this card came from (offered by the caller;
  // no link is drawn without it or without a conversation id).
  onSeeInChat?: (conversationId: string) => void;
  // P0: the caller gets the credential checkbox value — true only
  // when the user ticked "allow using my login for this step" on
  // this card. The model never sets it. dontAskAgain is the user's
  // explicit "don't ask this kind again" — a standing grant for
  // this exact tool + target, only when the card offers it
  // (approval.grantable) and the execution succeeds.
  onApprove: (credentialAuthorized: boolean, dontAskAgain?: boolean) => void | Promise<boolean>;
  // Deny with reason (spec 1): the reason is the user's own words,
  // optional — an empty reason still denies. Like onApprove, the
  // caller may report success (boolean) so the card can revert its
  // instant "Denying…" state when the request fails.
  onReject: (reason?: string) => void | Promise<boolean>;
  onUndo: () => void;
  // Lane F: when Windows Hello is switched on for approvals, the
  // Approve button says so — the click pops the OS prompt first,
  // and only a passed check approves. The label is the only change;
  // the gate itself is enforced by the server.
  helloRequired?: boolean;
  // G47: Esc leaves the card (focus back to the composer). It never
  // decides the approval.
  onEscape?: () => void;
  // House rule 2 (cards in chat): when the card belongs to a
  // browser-agent run, a password box is offered ON this card, in
  // the chat window itself. The value goes to the existing run-only
  // secret endpoint (memory only, never stored, never logged) — and,
  // when the user ticks "Save in Secrets" and gives the account id
  // (T11), the same value is ALSO saved into Secrets, so the next
  // login to that account reads it from there instead of asking
  // again. Both props are optional: panes without a run show no box.
  browserAgentRunId?: number | null;
  onSaveSecret?: (
    runId: number,
    name: string,
    value: string,
    saveToSecrets?: boolean,
    accountId?: string,
  ) => Promise<string>;
}) {
  // P0: credential authorisation lives on the card, not in the
  // model: unchecked by default, shown only for a browser_fill.
  const [allowCreds, setAllowCreds] = useState(false);
  // Deny-with-reason flow: Deny opens the reason field; Confirm
  // deny sends it (empty is fine); Back closes the field.
  const [denyOpen, setDenyOpen] = useState(false);
  const [denyReason, setDenyReason] = useState("");
  // Optimistic deciding state: set SYNCHRONOUSLY in the click handler,
  // so the button changes colour + label in the same tick as the tap —
  // the user never waits on the network. approve() runs the action
  // inside the POST (a 30s ping means a 30s round-trip) and the row
  // stays "pending" until it finishes, so without this the tap looks
  // dead. Reverted when the call reports failure; cleared when the
  // card's status moves on or a different approval takes its place.
  const [deciding, setDeciding] = useState<"approving" | "denying" | null>(
    null,
  );
  // Glow halo (Teji 2026-12-18): as soon as Approve is clicked, a
  // soft glowing ring spreads around the card and fades. Visual
  // only — approval flow/logic untouched; no glow on Deny. The
  // class stays when the status changes (decided card) so the halo
  // is not cut off by the collapse; reset on a new approval.
  const [glow, setGlow] = useState(false);
  // Fire a decision and revert the instant state if it did not land.
  // A void return means "no report" — the status change (or the next
  // poll) settles the card; a false promise means the request failed.
  function decide(
    kind: "approving" | "denying",
    fn: () => void | Promise<boolean>,
  ) {
    setDeciding(kind);
    if (kind === "approving") setGlow(true);
    try {
      const p = fn();
      if (p && typeof (p as Promise<boolean>).then === "function") {
        (p as Promise<boolean>)
          .then((ok) => {
            if (ok === false) setDeciding(null);
          })
          .catch(() => setDeciding(null));
      }
    } catch {
      setDeciding(null);
    }
  }
  // Input guard: Approve cannot fire within INPUT_GUARD_MS of this
  // approval appearing. Re-armed when a different approval takes
  // this card's place (polling the same approval does not re-arm).
  // The effect runs before any user interaction can reach the card,
  // so the guard is always armed in time.
  const mountedAt = useRef(Date.now());
  useEffect(() => {
    mountedAt.current = Date.now();
    setDenyOpen(false);
    setDenyReason("");
    setDeciding(null);
    setGlow(false);
  }, [approval.id]);
  useEffect(() => {
    if (
      approval.status !== "pending" &&
      approval.status !== "awaiting_second"
    ) {
      setDeciding(null);
    }
  }, [approval.status]);
  const guardPassed = () =>
    Date.now() - mountedAt.current >= INPUT_GUARD_MS;
  const cardRef = useRef<HTMLElement | null>(null);

  // G47: Tab cycles inside the card once focus is already in it;
  // Esc leaves the card. Neither ever pulls focus in.
  function onCardKeyDown(e: React.KeyboardEvent) {
    if (e.key === "Escape") {
      e.stopPropagation();
      if (onEscape) onEscape();
      else (document.activeElement as HTMLElement | null)?.blur();
      return;
    }
    if (e.key !== "Tab") return;
    const root = cardRef.current;
    if (!root) return;
    const focusables = Array.from(
      root.querySelectorAll<HTMLElement>(
        "button:not([disabled]), input:not([disabled]), a[href]",
      ),
    ).filter((el) => el.offsetParent !== null);
    if (focusables.length === 0) return;
    const first = focusables[0];
    const last = focusables[focusables.length - 1];
    if (e.shiftKey && document.activeElement === first) {
      e.preventDefault();
      last.focus();
    } else if (!e.shiftKey && document.activeElement === last) {
      e.preventDefault();
      first.focus();
    }
  }

  const [secretValue, setSecretValue] = useState("");
  const [secretNote, setSecretNote] = useState("");
  // T11: save this credential into Secrets as well (ticked by
  // default — a card credential is saved automatically), under the
  // account id the user gives here.
  const [saveSecret, setSaveSecret] = useState(true);
  const [secretAccountId, setSecretAccountId] = useState("");
  const isCredentialStep =
    approval.tool === "browser_fill" &&
    typeof approval.args?.allow_credentials === "boolean" &&
    approval.args.allow_credentials;
  const showSecretBox =
    isCredentialStep && browserAgentRunId != null && !!onSaveSecret;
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
  const displayWhat = displayApprovalWhat(approval);
  const tone = approval.kind === "delete" ? " approval-delete" : "";
  const glowClass = glow ? " approval-glow" : "";
  const diff = approval.diff ?? null;
  const diffSummary = diff
    ? ` (+${diff.added} −${diff.removed})`
    : "";
  const target = diffTarget(approval);
  const seeInChat =
    onSeeInChat && approval.conversation_id ? (
      <button
        type="button"
        className="btn"
        style={{ marginTop: 6 }}
        onClick={() => onSeeInChat(approval.conversation_id as string)}
      >
        See in chat
      </button>
    ) : null;

  // Decided cards collapse to one line (spec 1) — the diff stays
  // behind Details as the receipt (spec 19).
  if (approval.status === "rejected") {
    return (
      <article className={`approval${tone}${glowClass}`} aria-label="Approval">
        <p style={{ margin: 0, fontSize: 14 }}>
          Denied — {displayWhat}
          {approval.deny_reason ? ` — ${approval.deny_reason}` : ""}
        </p>
      </article>
    );
  }
  if (approval.status === "undone") {
    return (
      <article className={`approval${tone}${glowClass}`} aria-label="Approval">
        <p style={{ margin: 0, fontSize: 14 }}>
          Undone — {displayWhat}
          {diffSummary}
        </p>
        {diff && <DiffView diff={diff} target={target} />}
      </article>
    );
  }
  if (approval.status === "expired") {
    return (
      <article className={`approval${tone}${glowClass}`} aria-label="Approval">
        <p style={{ margin: 0, fontSize: 14 }}>
          Undo time is over — {displayWhat} is final.
        </p>
        {diff && <DiffView diff={diff} target={target} />}
      </article>
    );
  }
  if (approval.status === "executed") {
    if (approval.undoable && (approval.remaining ?? 0) > 0) {
      return (
        <article className={`approval${tone}${glowClass}`} aria-label="Approval">
          <div className="approval-decided">
            <span>
              Approved — {displayWhat}
              {diffSummary} · Undo{" "}
              <span className="countdown">
                {formatCountdown(approval.remaining ?? 0)}
              </span>
            </span>
            <button type="button" className="btn" onClick={onUndo}>
              Undo
            </button>
          </div>
          {diff && <DiffView diff={diff} target={target} />}
        </article>
      );
    }
    if (approval.result_ok === false) {
      const why = resultLine(approval);
      return (
        <article className={`approval${tone}${glowClass}`} aria-label="Approval">
          <p style={{ margin: 0, fontSize: 14 }} role="status">
            Failed — {displayWhat}
            {why ? ` · ${why}` : ""}
          </p>
          {seeInChat}
        </article>
      );
    }
    const line = resultLine(approval);
    return (
      <article className={`approval${tone}${glowClass}`} aria-label="Approval">
        <p style={{ margin: 0, fontSize: 14 }}>
          Approved — {displayWhat}
          {diffSummary}
          {line ? ` · ${line}` : ""} ·{" "}
          {approval.undoable
            ? "Undo time is over — the action is final."
            : "This action cannot be undone (deletes, shell, and browser/GUI actions have no Undo)."}
        </p>
        {diff && <DiffView diff={diff} target={target} />}
        {seeInChat}
      </article>
    );
  }
  if (approval.status === "awaiting_second") {
    return (
      <article
        className={`approval${tone}${glowClass}`}
        aria-label="Approval"
        ref={cardRef}
        onKeyDown={onCardKeyDown}
      >
        <div className="approval-head">
          <h4 className="approval-action">{displayWhat}</h4>
          <span className="tag undo-tag">Cannot be undone</span>
        </div>
        <p>
          <strong>Why:</strong> {approval.why}
        </p>
        <FileList approval={approval} />
        <p className="note">
          First confirmation received. Really delete it? This cannot
          be undone.
        </p>
        {denyOpen ? (
          <DenyReason
            reason={denyReason}
            onChange={setDenyReason}
            onConfirm={() => {
              decide("denying", () => onReject(denyReason));
            }}
            onBack={() => setDenyOpen(false)}
            busy={deciding === "denying"}
          />
        ) : (
          <div className="actions">
            <button
              type="button"
              className={
                deciding === "approving" ? "btn danger working" : "btn danger"
              }
              disabled={deciding !== null}
              onClick={() => {
                if (guardPassed())
                  decide("approving", () => onApprove(false));
              }}
            >
              {deciding === "approving"
                ? "Deleting…"
                : helloRequired
                  ? "Yes, delete it — Windows Hello (2 of 2)"
                  : "Yes, delete it (2 of 2)"}
            </button>
            <button type="button" className="btn" onClick={() => setDenyOpen(true)}>
              Deny
            </button>
          </div>
        )}
      </article>
    );
  }
  return (
    <article
      className={`approval${tone}${glowClass}`}
      aria-label="Approval"
      ref={cardRef}
      onKeyDown={onCardKeyDown}
    >
      <div className="approval-head">
        <h4 className="approval-action">{displayWhat}</h4>
        <span className="tag undo-tag">
          {approval.kind === "delete"
            ? "Cannot be undone"
            : "24h Undo available"}
        </span>
      </div>
      {diff && (
        <p className="diff-summary">
          Changes: +{diff.added} −{diff.removed} {target}
        </p>
      )}
      <p>
        <strong>Why:</strong> {approval.why}
      </p>
      <FileList approval={approval} />
      {diff && <DiffView diff={diff} target={target} />}
      {approval.tool === "write_file" && !diff && (
        <p className="note">
          The changes could not be shown — the current file could not
          be read. Approve only if you trust this step.
        </p>
      )}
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
      {showSecretBox && (
        <div style={{ marginTop: 8 }}>
          <p className="note">
            This step fills a password. Type it here — it is kept in
            memory for this run. Tick &ldquo;Save in Secrets&rdquo; to
            also keep it in Secrets for next time, under the account
            id below.
          </p>
          <div className="actions" style={{ gap: 8 }}>
            <input
              type="password"
              value={secretValue}
              onChange={(e) => setSecretValue(e.target.value)}
              placeholder="Password for this step"
              aria-label="Password for this step"
            />
            <button
              type="button"
              className="btn"
              disabled={
                !secretValue || (saveSecret && !secretAccountId.trim())
              }
              onClick={async () => {
                const note = await onSaveSecret!(
                  browserAgentRunId!,
                  "password",
                  secretValue,
                  saveSecret,
                  secretAccountId.trim() || undefined,
                );
                setSecretNote(note);
                setSecretValue("");
              }}
            >
              Save for this run
            </button>
          </div>
          <label className="cred-check">
            <input
              type="checkbox"
              checked={saveSecret}
              onChange={(e) => setSaveSecret(e.target.checked)}
            />
            Save in Secrets
          </label>
          {saveSecret && (
            <div className="actions" style={{ gap: 8 }}>
              <input
                value={secretAccountId}
                onChange={(e) => setSecretAccountId(e.target.value)}
                placeholder="Account id for Secrets — e.g. your login name on this site"
                aria-label="Account id for Secrets"
              />
            </div>
          )}
          {secretNote && <p className="note">{secretNote}</p>}
        </div>
      )}
      {denyOpen ? (
        <DenyReason
          reason={denyReason}
          onChange={setDenyReason}
          onConfirm={() => {
            decide("denying", () => onReject(denyReason));
          }}
          onBack={() => setDenyOpen(false)}
          busy={deciding === "denying"}
        />
      ) : (
        <>
          <div className="actions">
            <button
              type="button"
              className={
                deciding === "approving"
                  ? approval.kind === "delete"
                    ? "btn danger working"
                    : "btn approve working"
                  : approval.kind === "delete"
                    ? "btn danger"
                    : "btn approve"
              }
              disabled={deciding !== null}
              onClick={() => {
                if (guardPassed())
                  decide("approving", () => onApprove(allowCreds));
              }}
            >
              {deciding === "approving"
                ? approval.kind === "delete"
                  ? "Deleting…"
                  : "Approving…"
                : approval.kind === "delete"
                  ? helloRequired
                    ? "Confirm delete — Windows Hello (1 of 2)"
                    : "Confirm delete (1 of 2)"
                  : helloRequired
                    ? "Approve with Windows Hello"
                    : "Approve"}
            </button>
            {approval.grantable && approval.kind !== "delete" && (
              <button
                type="button"
                className={deciding === "approving" ? "btn working" : "btn"}
                disabled={deciding !== null}
                onClick={() => {
                  if (guardPassed())
                    decide("approving", () => onApprove(allowCreds, true));
                }}
              >
                {deciding === "approving"
                  ? "Approving…"
                  : "Approve + don&apos;t ask this kind again"}
              </button>
            )}
            <button type="button" className="btn" onClick={() => setDenyOpen(true)}>
              Deny
            </button>
          </div>
          {helloRequired && (
            <p className="note">
              Windows Hello is on for approvals: approving pops the
              fingerprint / PIN prompt first. If the check fails, nothing
              is approved.
            </p>
          )}
          {approval.grantable && approval.kind !== "delete" && (
            <p className="note">
              &ldquo;Don&apos;t ask this kind again&rdquo; covers only{" "}
              {approval.grant_scope ?? "this action"} — never deletes.
              Revoke it in Approvals.
            </p>
          )}
        </>
      )}
      <p className="note">
        {approval.kind === "delete"
          ? "Delete needs two confirmations. This cannot be undone."
          : "After you approve, Undo is available for 24 hours. The countdown starts then."}
      </p>
    </article>
  );
}

/** Deny with reason (spec 1): the reason is optional — Confirm deny
 * sends whatever is typed (possibly nothing); Back closes the field
 * without denying. `busy` is the card's optimistic deciding state:
 * while the deny is in flight the button turns amber and says
 * "Denying…" in the same tick as the tap, and cannot double-fire. */
function DenyReason({
  reason,
  onChange,
  onConfirm,
  onBack,
  busy = false,
}: {
  reason: string;
  onChange: (value: string) => void;
  onConfirm: () => void;
  onBack: () => void;
  busy?: boolean;
}) {
  return (
    <div>
      <label className="deny-reason">
        Why not? (optional)
        <input
          type="text"
          value={reason}
          onChange={(e) => onChange(e.target.value)}
          placeholder="e.g. wrong file"
          aria-label="Reason for denying"
        />
      </label>
      <div className="actions">
        <button
          type="button"
          className={busy ? "btn primary working" : "btn primary"}
          disabled={busy}
          onClick={onConfirm}
        >
          {busy ? "Denying…" : "Confirm deny"}
        </button>
        <button type="button" className="btn" onClick={onBack}>
          Back
        </button>
      </div>
    </div>
  );
}

function FileList({ approval }: { approval: Approval }) {
  if (!approval.files || approval.files.length === 0) return null;
  return (
    <div>
      <p>
        <strong>What it touches:</strong> {approval.files.length} file(s) ·{" "}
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
