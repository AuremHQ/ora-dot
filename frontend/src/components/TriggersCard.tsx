import { useCallback, useEffect, useRef, useState } from "react";
import { api, type ScheduledTask } from "../api/client";
import CardShell from "./CardShell";

/** Triggers and scheduled tasks as a chat card: the list, what fires
 * each one, when it runs next, and Pause / Resume. Nothing is deleted
 * or run from here — that stays in the full Tasks page. A second click
 * while one change is running does nothing. */
export default function TriggersCard() {
  const [tasks, setTasks] = useState<ScheduledTask[]>([]);
  const [state, setState] = useState<"loading" | "error" | "ready">("loading");
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState<number | null>(null);
  const busyRef = useRef(false);

  const load = useCallback(() => {
    api.tasks
      .list()
      .then((d) => {
        setTasks(d.tasks);
        setState("ready");
      })
      .catch(() => setState("error"));
  }, []);
  useEffect(load, [load]);

  async function toggle(t: ScheduledTask) {
    if (busyRef.current) return;
    busyRef.current = true;
    setBusy(t.id);
    setNote("");
    try {
      const r = await api.tasks.update(t.id, { enabled: !t.enabled });
      if (!r.ok) setNote("Could not change that. Try again.");
    } catch {
      setNote("Could not change that. Try again.");
    } finally {
      busyRef.current = false;
      setBusy(null);
      load();
    }
  }

  const empty = state === "ready" && tasks.length === 0;
  return (
    <CardShell
      title="Triggers"
      line="Your scheduled tasks and triggers. Pause one, or turn it back on."
      source="Tasks (this PC)"
      state={empty ? "empty" : state}
      errorText="Could not load triggers."
      emptyText="No triggers or scheduled tasks yet."
      onRetry={() => {
        setState("loading");
        load();
      }}
    >
      {note && (
        <p className="note" role="status">
          {note}
        </p>
      )}
      {tasks.length > 0 && (
        <ul>
          {tasks.map((t) => (
            <li key={t.id}>
              <strong>{t.name}</strong> <span className="tag">{t.trigger_kind}</span>
              {!t.enabled && <span className="tag">paused</span>}
              {t.enabled && t.next_run_at && (
                <div className="note">Next run: {t.next_run_at}</div>
              )}
              <div className="actions" style={{ marginTop: 4 }}>
                <button
                  type="button"
                  className="btn"
                  disabled={busy !== null}
                  onClick={() => void toggle(t)}
                >
                  {t.enabled ? "Pause" : "Resume"}
                </button>
              </div>
            </li>
          ))}
        </ul>
      )}
    </CardShell>
  );
}
