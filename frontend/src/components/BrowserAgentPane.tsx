import { useCallback, useEffect, useRef, useState } from "react";
import {
  api,
  type Approval,
  type BrowserAgentRun,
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
  onApprove: (
    id: number,
    credentialAuthorized: boolean,
    dontAskAgain?: boolean,
  ) => Promise<void>;
  onReject: (id: number, reason?: string) => Promise<void>;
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
    if (!run) return;
    if (run.status === "done" || run.status === "stopped" || run.status === "failed") {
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
                  await onApprove(
                    pendingFromList.id,
                    credentialAuthorized,
                    dontAskAgain,
                  );
                  await resume();
                }}
                onReject={async (reason) => {
                  await onReject(pendingFromList.id, reason);
                  await resume();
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
            </div>
          )}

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
