import { useCallback, useEffect, useRef, useState } from "react";
import {
  api,
  type Approval,
  type BrowserAgentRun,
  type ScreenshotInfo,
} from "../api/client";
import ApprovalCard from "./ApprovalCard";
import FileCard from "./FileCard";

/** Browser agent pane — the agent that does a web task in the real
 * browser on the user's PC. One task at a time: type it, start it, and
 * watch the steps. Every sensitive step (login, download, date change)
 * pauses here with its own Approve card — nothing sensitive runs
 * without the user's tap. A password the run needs is typed into the
 * secret box on the card, and lives only for this run.
 *
 * The demo task runs against Dot's own demo billing portal (no real
 * money, no real site): login, list 3 unpaid invoices ($27,615.50),
 * download INV-2047.pdf, move its payment to 28 Nov 2026. */

const DEMO_TASK =
  "Open the demo billing portal at http://127.0.0.1:8898/demo/invoices " +
  "and sign in as demo@harborline.example with password demo. " +
  "List the unpaid invoices. Download the INV-2047 PDF. " +
  "Move the INV-2047 payment date to 28 Nov 2026. " +
  "Then give me the Done summary: steps, time, approvals, confirmation.";

function statusLabel(run: BrowserAgentRun): string {
  switch (run.status) {
    case "running":
      return "Running…";
    case "awaiting_approval":
      return "Waiting for approval";
    case "done":
      return "Done";
    case "stopped":
      return "Stopped";
    case "failed":
      return "Failed";
    case "needs_user":
      return "Needs you — wall";
    case "queued":
    case "pending":
      return "Starting…";
    case "error":
      return "Failed";
  }
}

export default function BrowserAgentPane({
  approvals,
  onApprove,
  onReject,
  onUndo,
  helloRequired = false,
  initialTask,
  initialRunId,
  onTaskConsumed,
}: {
  approvals: Approval[];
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
  onUndo: (id: number) => Promise<void>;
  // Lane F: when Windows Hello is on for approvals, the card says so.
  helloRequired?: boolean;
  // Chat handoff (D-4): a task prefilled from a chat offer (the user
  // still taps Start — never auto-started), or a run to open from a
  // confirmed handoff. Both are optional; the pane works standalone.
  initialTask?: string;
  initialRunId?: number | null;
  onTaskConsumed?: () => void;
}) {
  const [task, setTask] = useState("");
  const [run, setRun] = useState<BrowserAgentRun | null>(null);
  const [error, setError] = useState("");
  const [starting, setStarting] = useState(false);
  const [secretName] = useState("password");
  const [secretValue, setSecretValue] = useState("");
  const [secretNote, setSecretNote] = useState("");
  // Lane K — watch (5.3), screenshot (4.5/4.6), ask (5.5), rewind (4.7).
  const [headed, setHeaded] = useState(false);
  const [watchBusy, setWatchBusy] = useState(false);
  const [watchNote, setWatchNote] = useState("");
  const [shot, setShot] = useState<ScreenshotInfo | null>(null);
  const [shotError, setShotError] = useState("");
  const [shotBusy, setShotBusy] = useState(false);
  const [askQ, setAskQ] = useState("");
  const [askA, setAskA] = useState("");
  const [askBusy, setAskBusy] = useState(false);
  const [rewindNote, setRewindNote] = useState("");
  const pollRef = useRef<ReturnType<typeof setInterval> | null>(null);

  const load = useCallback(async (id: number) => {
    try {
      setRun(await api.browserAgent.get(id));
    } catch {
      // Polling a finished run that was removed is not an error to show.
    }
  }, []);

  // Chat handoff: prefill the task once, and open a run the chat
  // started on the user's confirmation.
  useEffect(() => {
    if (initialTask) {
      setTask(initialTask);
      onTaskConsumed?.();
    }
  }, [initialTask, onTaskConsumed]);

  useEffect(() => {
    if (initialRunId) load(initialRunId);
  }, [initialRunId, load]);

  useEffect(() => {
    api.browser
      .status()
      .then((s) => setHeaded(!!s.headed))
      .catch(() => {});
  }, []);

  useEffect(() => {
    if (!run) return;
    if (
      run.status === "done" ||
      run.status === "stopped" ||
      run.status === "failed" ||
      run.status === "needs_user"
    ) {
      if (pollRef.current) clearInterval(pollRef.current);
      return;
    }
    pollRef.current = setInterval(() => load(run.id), 2000);
    return () => {
      if (pollRef.current) clearInterval(pollRef.current);
    };
  }, [run?.id, run?.status, load]);

  async function start(t: string) {
    const text = t.trim();
    if (!text || starting) return;
    setError("");
    setStarting(true);
    try {
      const created = await api.browserAgent.start(text);
      setRun(created);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not start the run.");
    } finally {
      setStarting(false);
    }
  }

  async function resume() {
    if (!run) return;
    try {
      setRun(await api.browserAgent.resume(run.id));
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not resume the run.");
    }
  }

  async function stop() {
    if (!run) return;
    try {
      const r = await api.browserAgent.stop(run.id);
      if (r.run) setRun(r.run);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not stop the run.");
    }
  }

  // Lane K (5.3): take control — the run stops, the browser stays
  // open for the user to click and type in.
  async function takeControl() {
    if (!run) return;
    try {
      const r = await api.browserAgent.takeControl(run.id);
      if (r.run) setRun(r.run);
    } catch (e) {
      setError(
        e instanceof Error ? e.message : "Could not take control.",
      );
    }
  }

  // Lane K (5.3): show the real browser window, or hide it again.
  // A running browser restarts when its mode changes — the open page
  // is lost, and the server says so.
  async function toggleWatch() {
    if (watchBusy) return;
    setWatchBusy(true);
    setWatchNote("");
    try {
      const r = await api.browser.watch(!headed);
      if (!r.ok) {
        setWatchNote(r.error || "Could not change the browser view.");
      } else {
        setHeaded(!!r.headed);
        setWatchNote(r.note || "");
      }
    } catch (e) {
      setWatchNote(e instanceof Error ? e.message : "Could not change the browser view.");
    } finally {
      setWatchBusy(false);
    }
  }

  // Lane K (4.5/4.6): capture the open page, or the whole desktop.
  async function takeShot(kind: "browser" | "screen") {
    if (shotBusy) return;
    setShotBusy(true);
    setShotError("");
    try {
      const r =
        kind === "browser"
          ? await api.browser.screenshot()
          : await api.browser.screenScreenshot();
      if (!r.ok) {
        setShotError(r.error || "Could not take the screenshot.");
        setShot(null);
      } else {
        setShot(r);
      }
    } catch (e) {
      setShotError(e instanceof Error ? e.message : "Could not take the screenshot.");
      setShot(null);
    } finally {
      setShotBusy(false);
    }
  }

  // Lane K (5.5): ask Dot about the page open right now.
  async function askPage() {
    const q = askQ.trim();
    if (!q || askBusy) return;
    setAskBusy(true);
    setAskA("");
    try {
      const r = await api.browser.ask(q);
      setAskA(r.ok ? r.reply || "(no answer)" : r.error || "Could not ask about the page.");
    } catch (e) {
      setAskA(e instanceof Error ? e.message : "Could not ask about the page.");
    } finally {
      setAskBusy(false);
    }
  }

  // Lane K (4.7): rewind this run — undo every undoable change it
  // made, newest first. What cannot be undone is listed, not hidden.
  async function rewindRun() {
    if (!run) return;
    setRewindNote("");
    try {
      const r = await api.approvals.rewind(`browser-agent-${run.id}`);
      if (!r.ok) {
        setRewindNote(r.error || "Could not rewind the run.");
        return;
      }
      const undone = (r.undone || []).length;
      const skipped = r.skipped || [];
      setRewindNote(
        `Rewound ${undone} change(s).` +
          (skipped.length
            ? ` ${skipped.length} could not be undone: ` +
              skipped.map((s) => `${s.tool} — ${s.reason}`).join("; ")
            : " Nothing was left un-undone."),
      );
      await load(run.id);
    } catch (e) {
      setRewindNote(e instanceof Error ? e.message : "Could not rewind the run.");
    }
  }

  async function giveSecret() {
    if (!run || !secretValue) return;
    setSecretNote("");
    try {
      const r = await api.browserAgent.secret(run.id, secretName, secretValue);
      if (r.ok) {
        setSecretNote(`Secret '${secretName}' given — for this run only.`);
        setSecretValue("");
      } else {
        setSecretNote(r.error || "Could not give the secret.");
      }
    } catch (e) {
      setSecretNote(e instanceof Error ? e.message : "Could not give the secret.");
    }
  }

  const pending = run?.pending_approval ?? null;
  const awaiting = run?.status === "awaiting_approval";
  // The approval card lives in the shared approvals list too; show it
  // here when this run is the one waiting.
  const pendingFromList = pending
    ? approvals.find((a) => a.id === pending.id) ?? pending
    : null;
  const isCredentialStep =
    pendingFromList?.tool === "browser_fill" &&
    typeof pendingFromList.args?.allow_credentials === "boolean" &&
    pendingFromList.args.allow_credentials;

  return (
    <div className="section">
      <h2>Browser Agent</h2>
      <p className="note">
        Dot does a web task in the real browser on your PC — login, list,
        download, move a date — one step at a time. Every sensitive step
        waits for your approval. Nothing is paid, nothing is bought,
        nothing is deleted. For example: “Create a new repository on
        GitHub named my-project”, “Log in to GitHub and show my
        repositories”, or “Download the invoice from …”.
      </p>

      <div className="actions" style={{ gap: 8, flexWrap: "wrap" }}>
        <input
          type="text"
          value={task}
          onChange={(e) => setTask(e.target.value)}
          placeholder="What should Dot do in the browser?"
          aria-label="Browser task"
          style={{ flex: 1, minWidth: 240 }}
        />
        <button
          type="button"
          className="btn"
          disabled={starting || !task.trim()}
          onClick={() => start(task)}
        >
          {starting ? "Starting…" : "Start"}
        </button>
        <button
          type="button"
          className="btn"
          disabled={starting}
          onClick={() => start(DEMO_TASK)}
        >
          Run the demo (invoices)
        </button>
      </div>
      {error && (
        <p className="note" role="alert">
          {error}
        </p>
      )}

      {/* Lane K (5.3/4.5/4.6): watch the real browser, capture what
          is on screen. The screenshot is a picture for you — Dot
          understands the page from its text, not from the pixels. */}
      <div className="actions" style={{ gap: 8, flexWrap: "wrap" }}>
        <button
          type="button"
          className="btn"
          disabled={watchBusy}
          onClick={toggleWatch}
        >
          {watchBusy
            ? "Working…"
            : headed
              ? "Hide the browser window"
              : "Watch the browser"}
        </button>
        <button
          type="button"
          className="btn"
          disabled={shotBusy}
          onClick={() => takeShot("browser")}
        >
          {shotBusy ? "Working…" : "Screenshot this page"}
        </button>
        <button
          type="button"
          className="btn"
          disabled={shotBusy}
          onClick={() => takeShot("screen")}
        >
          Screenshot my screen
        </button>
      </div>
      {watchNote && <p className="note">{watchNote}</p>}
      {headed && (
        <p className="note">
          The browser window is visible — you can watch Dot work in
          it. Use “Take control” on a run to click and type yourself.
        </p>
      )}
      {shotError && (
        <p className="note" role="alert">
          {shotError}
        </p>
      )}
      {shot && shot.filename && (
        <figure style={{ margin: "12px 0" }}>
          <img
            src={`/api/browser/screenshots/${shot.filename}`}
            alt={shot.title ? `Screenshot of ${shot.title}` : "Screenshot of the open page"}
            style={{ maxWidth: 640, border: "1px solid var(--line)" }}
          />
          <figcaption className="note">
            {shot.filename}
            {shot.width && shot.height ? ` · ${shot.width}×${shot.height}` : ""}
            {shot.url ? ` · ${shot.url}` : ""} — Dot reads the page
            text; this picture is for you to see.
          </figcaption>
        </figure>
      )}

      {/* Lane K (5.5): chat with the current page — ask Dot about
          the page open in the browser right now. */}
      <div className="actions" style={{ gap: 8, flexWrap: "wrap", marginTop: 8 }}>
        <input
          type="text"
          value={askQ}
          onChange={(e) => setAskQ(e.target.value)}
          onKeyDown={(e) => e.key === "Enter" && askPage()}
          placeholder="Ask Dot about the open page…"
          aria-label="Ask about the open page"
          style={{ flex: 1, minWidth: 240 }}
        />
        <button
          type="button"
          className="btn"
          disabled={askBusy || !askQ.trim()}
          onClick={askPage}
        >
          {askBusy ? "Asking…" : "Ask about this page"}
        </button>
      </div>
      {askA && <p>{askA}</p>}

      {run && (
        <article className="approval" aria-label="Browser agent run">
          <h4>
            Run #{run.id} — {statusLabel(run)}
          </h4>
          <p>{run.task}</p>
          <p className="note">
            Driver: {run.driver} · Turn {run.steps.length} ·{" "}
            {run.seconds}s so far
          </p>

          {run.steps.length > 0 && (
            <ol>
              {run.steps.map((s, i) => (
                <li key={i}>
                  {s.what}
                  <span className="note"> ({s.tool})</span>
                </li>
              ))}
            </ol>
          )}

          {awaiting && pendingFromList && (
            <>
              <p>
                <strong>Waiting for your approval:</strong>
              </p>
              <ApprovalCard
                approval={pendingFromList}
                onApprove={async (credentialAuthorized, dontAskAgain) => {
                  // Report the outcome to the card (Approve button
                  // fix): the card reverts its instant amber state
                  // when the call fails. Resume runs either way, as
                  // before — the pane shows the run's real state.
                  const ok = await onApprove(
                    pendingFromList.id,
                    credentialAuthorized,
                    dontAskAgain,
                  );
                  await resume();
                  return ok;
                }}
                onReject={async (reason) => {
                  const ok = await onReject(pendingFromList.id, reason);
                  await resume();
                  return ok;
                }}
                onUndo={async () => {
                  await onUndo(pendingFromList.id);
                }}
                helloRequired={helloRequired}
              />
              {isCredentialStep && (
                <div style={{ marginTop: 8 }}>
                  <p className="note">
                    This step fills a password. Type it here — it is kept
                    in memory for this run only, never stored, never
                    logged. Send it, then approve the card above.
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
                      disabled={!secretValue}
                      onClick={giveSecret}
                    >
                      Send for this run only
                    </button>
                  </div>
                  {secretNote && <p className="note">{secretNote}</p>}
                </div>
              )}
              {!isCredentialStep && (
                <p className="note">
                  After approving or rejecting above, the run continues or
                  stops. If you approved, press Resume below if it does
                  not continue on its own.
                </p>
              )}
              <div className="actions" style={{ marginTop: 8 }}>
                <button type="button" className="btn" onClick={resume}>
                  Resume
                </button>
              </div>
            </>
          )}

          {run.status === "running" && (
            <div className="actions" style={{ marginTop: 8 }}>
              <button type="button" className="btn" onClick={stop}>
                Stop
              </button>
              <button type="button" className="btn" onClick={takeControl}>
                Take control
              </button>
            </div>
          )}

          {run.status === "awaiting_approval" && (
            <div className="actions" style={{ marginTop: 8 }}>
              <button type="button" className="btn" onClick={takeControl}>
                Take control
              </button>
            </div>
          )}

          {/* Lane K (5.4): the run hit a CAPTCHA / login wall and
              stopped honestly. Dot did NOT get through — take control
              in the browser and do it yourself, then start a new run
              to continue. */}
          {run.status === "needs_user" && (
            <>
              <p role="alert">
                <strong>Needs you — Dot hit a wall.</strong>{" "}
                {run.detail ||
                  "The page asked for a CAPTCHA or a sign-in Dot cannot get past."}
              </p>
              <p className="note">
                Dot stopped here on purpose: it never pretends it got
                through a CAPTCHA or a login wall. Take control below
                and solve it in the browser yourself — the browser
                stays open for you.
              </p>
              <div className="actions" style={{ marginTop: 8 }}>
                <button type="button" className="btn" onClick={takeControl}>
                  Take control
                </button>
              </div>
            </>
          )}

          {/* Lane K (4.7): rewind this run's changes, newest first. */}
          {(run.status === "done" ||
            run.status === "stopped" ||
            run.status === "failed" ||
            run.status === "needs_user") && (
            <div className="actions" style={{ marginTop: 8 }}>
              <button type="button" className="btn" onClick={rewindRun}>
                Rewind this run&apos;s changes
              </button>
            </div>
          )}
          {rewindNote && <p className="note">{rewindNote}</p>}

          {run.status === "done" && (
            <>
              <h4>Done — summary</h4>
              <p>{run.summary || "Task finished."}</p>
              <ul>
                <li>
                  Steps: <strong>{run.steps.length}</strong>
                </li>
                <li>
                  Time: <strong>{run.seconds}s</strong>
                </li>
                <li>
                  Approvals:{" "}
                  <strong>
                    {run.approvals_granted} granted, {run.approvals_denied}{" "}
                    denied
                  </strong>
                </li>
                {run.confirmation && (
                  <li>
                    Confirmation: <strong>{run.confirmation}</strong>
                  </li>
                )}
                {run.downloads.length > 0 && (
                  <li>
                    Downloads:
                    {run.downloads.map((d) => (
                      <FileCard
                        key={d}
                        name={d.split(/[\\/]/).pop() || d}
                        path={d}
                      />
                    ))}
                  </li>
                )}
              </ul>
              {run.outstanding.length > 0 && (
                <p className="note">
                  Still open: {run.outstanding.join("; ")}
                </p>
              )}
            </>
          )}

          {run.status === "stopped" && (
            <p>{run.summary || "Stopped. Nothing was changed after the stop."}</p>
          )}
          {run.status === "failed" && (
            <p>{run.summary || "The run failed. Nothing was changed after the failure."}</p>
          )}
        </article>
      )}
    </div>
  );
}
