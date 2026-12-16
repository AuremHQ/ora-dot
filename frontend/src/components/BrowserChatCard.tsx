import { useCallback, useEffect, useRef, useState } from "react";
import {
  api,
  type Approval,
  type BrowserAgentRun,
  type ScreenshotInfo,
} from "../api/client";
import { browserCardPatch } from "../cards";
import ApprovalCard from "./ApprovalCard";
import FileCard from "./FileCard";

/** Inline browser-task card in the chat thread (Dec 13 2026).
 *
 * Teji's rule: ALL options in the SAME chat window. A browser-task
 * request in chat used to render an "Open in Browser Agent" button
 * that left the chat for a separate page, where the user had to
 * press Start a second time (and could land on a blank/stuck page).
 * This card replaces that handoff:
 *
 * - an offer (`task`, no run yet) shows ONE Start button here in the
 *   thread; pressing it is the creating action — one call to the
 *   existing POST /api/browser-agent/run, which creates AND starts
 *   the run. No navigation, no second Start elsewhere. (The run is
 *   never auto-started by rendering: the user's Start tap in chat
 *   is the explicit go, same gate as before, one window fewer.)
 * - a confirmed handoff (`initialRunId`, already started by the
 *   backend) loads and polls that run in place.
 * - status, turn, progress, current URL, screenshot/watch, stop,
 *   take-control, retry, the result, and the approval prompt when a
 *   gate waits all render inside this card. Errors are inline with
 *   a Retry that acts in place.
 *
 * Run shape (existing API, read defensively): BrowserAgentRun
 * {id, task, status, steps[{turn,tool,what,args}], summary, detail,
 * pending_approval?, downloads, seconds, ...} plus the optional
 * live fields {turn, current_url, progress, error, screenshot_url,
 * result} — when the backend does not send them, turn and current
 * URL are derived from the last step. Polling is 2s while the run
 * is non-terminal and is cleaned up on unmount / terminal state.
 * Colours/styles are the existing .approval/.btn/.note classes. */

export const BROWSER_CARD_POLL_MS = 2000;

const TERMINAL = new Set([
  "done",
  "stopped",
  "failed",
  "error",
  "needs_user",
  "cancelled",
]);

function statusLabel(run: BrowserAgentRun | null, starting: boolean): string {
  if (starting) return "Starting…";
  if (!run) return "Ready to start";
  switch (run.status) {
    case "queued":
    case "pending":
      return "Starting…";
    case "running":
      return "Running…";
    case "awaiting_approval":
      return "Waiting for approval";
    case "done":
      return "Done";
    case "stopped":
      return "Stopped";
    case "failed":
    case "error":
      return "Failed";
    case "needs_user":
      return "Needs you — wall";
    default:
      return String(run.status || "Running…");
  }
}

/** The page the run is on: the API's current_url when sent, else
 * the last browser_open step's URL. about:blank is never shown as a
 * working state — it reads as "opening the page". */
function currentUrl(run: BrowserAgentRun): string | null {
  const direct = (run.current_url || "").trim();
  if (direct && direct !== "about:blank") return direct;
  const steps = run.steps ?? [];
  for (let i = steps.length - 1; i >= 0; i--) {
    const url = steps[i]?.args?.url;
    if (typeof url === "string" && url.trim()) return url.trim();
  }
  return direct || null;
}

function progressLine(run: BrowserAgentRun): string | null {
  const p = run.progress;
  if (typeof p === "string" && p.trim()) return p.trim();
  if (typeof p === "number" && Number.isFinite(p)) {
    const pct = p <= 1 ? Math.round(p * 100) : Math.round(p);
    return `${Math.min(100, Math.max(0, pct))}%`;
  }
  const steps = run.steps ?? [];
  const last = steps[steps.length - 1];
  return last?.what?.trim() ? last.what.trim() : null;
}

function safeImgSrc(src: string | null | undefined): string | null {
  const s = (src || "").trim();
  if (!s) return null;
  return s.startsWith("/") || s.startsWith("api/") || /^https?:\/\//i.test(s) ? s : null;
}

export default function BrowserChatCard({
  task,
  initialRunId,
  approvals,
  onApprove,
  onReject,
  onUndo,
  helloRequired = false,
  onSaveSecret,
  onRunActiveChange,
  onStateChange,
  initialStale = false,
}: {
  /** Offer task from the chat reply (no run yet), or the task
   * behind `initialRunId` when the reply carried it. */
  task?: string | null;
  /** A run the backend already started (confirmed handoff). */
  initialRunId?: number | null;
  approvals: Approval[];
  onApprove: (
    id: number,
    credentialAuthorized: boolean,
    dontAskAgain?: boolean,
  ) => Promise<boolean>;
  onReject: (id: number, reason?: string) => Promise<boolean>;
  onUndo: (id: number) => Promise<void>;
  helloRequired?: boolean;
  onSaveSecret?: (
    runId: number,
    name: string,
    value: string,
    saveToSecrets?: boolean,
    accountId?: string,
  ) => Promise<string>;
  /** Tells App this run's approval is shown inline, so the bottom
   * dock does not show the same prompt a second time. Called with
   * active=false on unmount so the dock fallback returns. */
  onRunActiveChange?: (runId: number, active: boolean) => void;
  /** Sidebar v3 chunk 0: report the card's latest state so a reload
   * restores it. Called only when the state really changed. */
  onStateChange?: (patch: Record<string, unknown>) => void;
  /** The stored card was live but is older than the stale window:
   * the server marked it "interrupted" until the run is read again. */
  initialStale?: boolean;
}) {
  const [run, setRun] = useState<BrowserAgentRun | null>(null);
  const [error, setError] = useState("");
  const [starting, setStarting] = useState(false);
  const [busy, setBusy] = useState("");
  const [headed, setHeaded] = useState(false);
  const [watchNote, setWatchNote] = useState("");
  const [shot, setShot] = useState<ScreenshotInfo | null>(null);
  const [shotError, setShotError] = useState("");
  const mountedRef = useRef(true);
  // Synchronous double-click guard: state alone can lag a fast
  // second tap and start two runs for one task.
  const startingRef = useRef(false);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const taskText = (run?.task || task || "").trim();
  const activeRunId = run?.id ?? initialRunId ?? null;

  // Register the inline run with App (dock de-duplication).
  useEffect(() => {
    if (!activeRunId || !onRunActiveChange) return;
    onRunActiveChange(activeRunId, true);
    return () => onRunActiveChange(activeRunId, false);
  }, [activeRunId, onRunActiveChange]);

  // Save the card's state whenever its visible state changes.
  const lastSig = useRef("");
  const stateCb = useRef(onStateChange);
  stateCb.current = onStateChange;
  useEffect(() => {
    if (!run || !stateCb.current) return;
    const step = run.steps?.length ? run.steps[run.steps.length - 1] : null;
    const patch: Record<string, unknown> = {
      run_id: run.id,
      ...browserCardPatch({
        status: run.status,
        summary: run.summary,
        turn: step?.turn,
        tool: step?.tool,
        what: step?.what,
      }),
    };
    if (run.pending_approval_id) {
      patch.approval = { id: run.pending_approval_id, state: "pending" };
    }
    const sig = JSON.stringify(patch);
    if (sig === lastSig.current) return;
    lastSig.current = sig;
    stateCb.current(patch);
  }, [run]);

  const load = useCallback(async (id: number, quiet = false) => {
    try {
      const fresh = await api.browserAgent.get(id);
      if (!mountedRef.current) return;
      setRun(fresh);
      setError((prev) =>
        !quiet || prev.startsWith("Could not refresh") ? "" : prev,
      );
    } catch (e) {
      if (!mountedRef.current) return;
      // A failed poll keeps the last known state on the card and
      // says so inline — never a blank card.
      setError(
        e instanceof Error
          ? `Could not refresh this run: ${e.message}`
          : "Could not refresh this run.",
      );
    }
  }, []);

  // Confirmed handoff: the run already exists — load it in place.
  useEffect(() => {
    if (initialRunId) void load(initialRunId);
  }, [initialRunId, load]);

  // Poll while non-terminal; cleanup on terminal state / unmount.
  const runId = run?.id;
  const runStatus = run?.status;
  useEffect(() => {
    if (!runId || !runStatus || TERMINAL.has(runStatus)) return;
    const t = setInterval(() => void load(runId, true), BROWSER_CARD_POLL_MS);
    return () => clearInterval(t);
  }, [runId, runStatus, load]);

  // Watch state, once a run exists (existing browser API).
  useEffect(() => {
    if (!runId) return;
    api.browser
      .status()
      .then((s) => {
        if (mountedRef.current) setHeaded(!!s.headed);
      })
      .catch(() => {});
  }, [runId]);

  async function start() {
    if (!taskText || startingRef.current) return;
    startingRef.current = true;
    setError("");
    setStarting(true);
    try {
      // One call creates AND starts the run (existing endpoint).
      const created = await api.browserAgent.start(taskText);
      if (!mountedRef.current) return;
      setRun(created);
      setShot(null);
    } catch (e) {
      if (!mountedRef.current) return;
      setError(
        e instanceof Error ? e.message : "Could not start the browser task.",
      );
    } finally {
      startingRef.current = false;
      if (mountedRef.current) setStarting(false);
    }
  }

  async function resume(silent = false) {
    if (!run) return;
    try {
      const fresh = await api.browserAgent.resume(run.id);
      if (mountedRef.current) setRun(fresh);
    } catch (e) {
      // After an approval decision the run may legitimately not be
      // resumable yet (e.g. a delete's second confirmation) — the
      // card reloads and shows the real state instead of an error.
      if (silent) {
        void load(run.id, true);
        return;
      }
      if (mountedRef.current) {
        setError(e instanceof Error ? e.message : "Could not resume the run.");
      }
    }
  }

  async function stopOrTakeControl(kind: "stop" | "takeControl") {
    if (!run || busy) return;
    setBusy(kind);
    setError("");
    try {
      const r =
        kind === "stop"
          ? await api.browserAgent.stop(run.id)
          : await api.browserAgent.takeControl(run.id);
      if (!mountedRef.current) return;
      if (r.run) setRun(r.run);
      else if (!r.ok) {
        setError(
          r.error ||
            (kind === "stop"
              ? "Could not stop the run."
              : "Could not take control."),
        );
      } else void load(run.id, true);
    } catch (e) {
      if (mountedRef.current) {
        setError(
          e instanceof Error
            ? e.message
            : kind === "stop"
              ? "Could not stop the run."
              : "Could not take control.",
        );
      }
    } finally {
      if (mountedRef.current) setBusy("");
    }
  }

  async function toggleWatch() {
    if (busy) return;
    setBusy("watch");
    setWatchNote("");
    try {
      const r = await api.browser.watch(!headed);
      if (!mountedRef.current) return;
      if (!r.ok) setWatchNote(r.error || "Could not change the browser view.");
      else {
        setHeaded(!!r.headed);
        setWatchNote(r.note || "");
      }
    } catch (e) {
      if (mountedRef.current) {
        setWatchNote(
          e instanceof Error ? e.message : "Could not change the browser view.",
        );
      }
    } finally {
      if (mountedRef.current) setBusy("");
    }
  }

  async function takeShot() {
    if (busy) return;
    setBusy("shot");
    setShotError("");
    try {
      const r = await api.browser.screenshot();
      if (!mountedRef.current) return;
      if (!r.ok) {
        setShotError(r.error || "Could not take the screenshot.");
        setShot(null);
      } else setShot(r);
    } catch (e) {
      if (!mountedRef.current) return;
      setShotError(
        e instanceof Error ? e.message : "Could not take the screenshot.",
      );
      setShot(null);
    } finally {
      if (mountedRef.current) setBusy("");
    }
  }

  const steps = run?.steps ?? [];
  const turn = run?.turn ?? (run ? steps.length : null);
  const url = run ? currentUrl(run) : null;
  const progress = run ? progressLine(run) : null;
  const terminal = !!run && TERMINAL.has(run.status);
  const live = !!run && !terminal;
  const awaiting = run?.status === "awaiting_approval";
  // The approval prompt, inline: the run's own pending approval, or
  // the matching waiting approval from App's list.
  const pendingRaw =
    run?.pending_approval ??
    (run
      ? approvals.find(
          (a) =>
            (a.status === "pending" || a.status === "awaiting_second") &&
            (a.id === run.pending_approval_id ||
              a.run_id === `browser-agent-${run.id}`),
        ) ?? null
      : null);
  const pending =
    pendingRaw &&
    (pendingRaw.status === "pending" ||
      pendingRaw.status === "awaiting_second")
      ? pendingRaw
      : null;
  const resultText = (run?.result || run?.summary || "").trim();
  const runError = (run?.error || "").trim();
  const shotSrc =
    safeImgSrc(
      shot?.filename ? `/api/browser/screenshots/${shot.filename}` : null,
    ) ?? safeImgSrc(run?.screenshot_url);

  return (
    <article
      className="approval"
      aria-label="Browser task"
      id={run ? `browser-card-${run.id}` : initialRunId ? `browser-card-${initialRunId}` : undefined}
      tabIndex={-1}
    >
      <h4>
        Browser task{run ? ` #${run.id}` : ""} —{" "}
        {statusLabel(run, starting)}
      </h4>
      {taskText && <p>{taskText}</p>}

      {!run && !initialRunId && (
        <p className="note">
          Runs here in this chat — progress, the page, and any approval
          Dot needs appear in this card.
        </p>
      )}
      {!run && initialRunId && !error && (
        <p className="note">Loading this run…</p>
      )}

      {run && (
        <p className="note">
          Turn {turn && turn > 0 ? turn : steps.length || "—"}
          {typeof run.seconds === "number" ? ` · ${run.seconds}s so far` : ""}
          {progress ? ` · ${progress}` : ""}
        </p>
      )}
      {run && url && url !== "about:blank" && (
        <p className="note" style={{ wordBreak: "break-all" }}>
          Current page:{" "}
          {/^https?:\/\//i.test(url) ? (
            <a href={url} target="_blank" rel="noreferrer">
              {url}
            </a>
          ) : (
            url
          )}
        </p>
      )}
      {run && live && (!url || url === "about:blank") && (
        <p className="note">Opening the page…</p>
      )}

      {shotSrc && (
        <figure style={{ margin: "12px 0" }}>
          <img
            src={shotSrc}
            alt={
              shot?.title
                ? `Screenshot of ${shot.title}`
                : "Screenshot of the open page"
            }
            style={{ maxWidth: "100%", border: "1px solid var(--line)" }}
          />
          {shot?.url && shot.url !== url && (
            <figcaption className="note">{shot.url}</figcaption>
          )}
        </figure>
      )}
      {shotError && (
        <p className="note" role="alert">
          {shotError}
        </p>
      )}
      {watchNote && <p className="note">{watchNote}</p>}
      {headed && run && (
        <p className="note">
          The browser window is visible — you can watch Dot work in it.
          Use “Take control” to click and type yourself.
        </p>
      )}

      {steps.length > 0 && (
        <details className="approval-details">
          <summary>Steps so far ({steps.length})</summary>
          <ol>
            {steps.map((s, i) => (
              <li key={i}>{s.what}</li>
            ))}
          </ol>
        </details>
      )}

      {awaiting && pending && (
        <>
          <p>
            <strong>Waiting for your approval:</strong>
          </p>
          <ApprovalCard
            approval={pending}
            onApprove={async (credentialAuthorized, dontAskAgain) => {
              const ok = await onApprove(
                pending.id,
                credentialAuthorized,
                dontAskAgain,
              );
              if (ok) {
                stateCb.current?.({
                  approval: { id: pending.id, state: "approved" },
                });
                await resume(true);
              }
              return ok;
            }}
            onReject={async (reason) => {
              const ok = await onReject(pending.id, reason);
              if (ok) {
                stateCb.current?.({
                  approval: { id: pending.id, state: "rejected" },
                });
                await resume(true);
              }
              return ok;
            }}
            onUndo={async () => {
              await onUndo(pending.id);
            }}
            helloRequired={helloRequired}
            browserAgentRunId={run.id}
            onSaveSecret={onSaveSecret}
          />
        </>
      )}
      {awaiting && !pending && (
        <p className="note">
          Waiting for approval — if you already decided, press Resume.
        </p>
      )}

      {run?.status === "needs_user" && (
        <p role="alert">
          <strong>Needs you — Dot hit a wall.</strong>{" "}
          {run.detail ||
            runError ||
            "The page asked for a CAPTCHA or a sign-in Dot cannot get past."}{" "}
          Take control below and solve it in the browser yourself — the
          browser stays open for you.
        </p>
      )}
      {(run?.status === "failed" || run?.status === "error") && (
        <p role="alert">
          {runError ||
            resultText ||
            "The run failed. Nothing was changed after the failure."}
        </p>
      )}
      {run?.status === "done" && (
        <>
          <h4>Done — result</h4>
          <p>{resultText || "Task finished."}</p>
          <ul>
            <li>
              Steps: <strong>{steps.length}</strong>
            </li>
            {typeof run.seconds === "number" && (
              <li>
                Time: <strong>{run.seconds}s</strong>
              </li>
            )}
            {run.confirmation && (
              <li>
                Confirmation: <strong>{run.confirmation}</strong>
              </li>
            )}
            {(run.downloads ?? []).length > 0 && (
              <li>
                Downloads:
                {(run.downloads ?? []).map((d) => (
                  <FileCard
                    key={d}
                    name={d.split(/[\\/]/).pop() || d}
                    path={d}
                  />
                ))}
              </li>
            )}
          </ul>
          {(run.outstanding ?? []).length > 0 && (
            <p className="note">
              Still open: {(run.outstanding ?? []).join("; ")}
            </p>
          )}
        </>
      )}
      {run?.status === "stopped" && (
        <p>{resultText || "Stopped. Nothing was changed after the stop."}</p>
      )}

      {initialStale && !run && !error && (
        <p className="note" data-testid="card-interrupted">
          This run was interrupted. Checking its last state…
        </p>
      )}

      {error && (
        <p className="note" role="alert">
          {error}{" "}
          {!run && (initialRunId || taskText) && (
            <button
              type="button"
              className="btn btn-sm"
              disabled={starting}
              onClick={() =>
                initialRunId ? void load(initialRunId) : void start()
              }
            >
              Retry
            </button>
          )}
          {run && live && (
            <button
              type="button"
              className="btn btn-sm"
              onClick={() => void load(run.id)}
            >
              Retry
            </button>
          )}
        </p>
      )}

      <div className="actions" style={{ marginTop: 8 }}>
        {!run && !initialRunId && (
          <button
            type="button"
            className="btn primary"
            disabled={starting || !taskText}
            onClick={() => void start()}
          >
            {starting ? "Starting…" : "Start"}
          </button>
        )}
        {live && (
          <>
            <button
              type="button"
              className="btn"
              disabled={!!busy}
              onClick={() => void stopOrTakeControl("stop")}
            >
              {busy === "stop" ? "Stopping…" : "Stop"}
            </button>
            <button
              type="button"
              className="btn"
              disabled={!!busy}
              onClick={() => void stopOrTakeControl("takeControl")}
            >
              {busy === "takeControl" ? "Working…" : "Take control"}
            </button>
          </>
        )}
        {awaiting && !pending && (
          <button
            type="button"
            className="btn"
            onClick={() => void resume()}
          >
            Resume
          </button>
        )}
        {run?.status === "needs_user" && (
          <button
            type="button"
            className="btn"
            disabled={!!busy}
            onClick={() => void stopOrTakeControl("takeControl")}
          >
            Take control
          </button>
        )}
        {run && (
          <>
            <button
              type="button"
              className="btn"
              disabled={!!busy}
              onClick={() => void toggleWatch()}
            >
              {busy === "watch"
                ? "Working…"
                : headed
                  ? "Hide the browser window"
                  : "Watch the browser"}
            </button>
            <button
              type="button"
              className="btn"
              disabled={!!busy}
              onClick={() => void takeShot()}
            >
              {busy === "shot" ? "Working…" : "Screenshot this page"}
            </button>
          </>
        )}
        {terminal && taskText && (
          <button
            type="button"
            className="btn primary"
            disabled={starting}
            onClick={() => void start()}
          >
            {starting
              ? "Starting…"
              : run?.status === "done"
                ? "Run again"
                : "Retry"}
          </button>
        )}
      </div>
    </article>
  );
}
