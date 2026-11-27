import { useState } from "react";
import type { ScheduledTask } from "../api/client";
import EmptyState from "./EmptyState";

/** Scheduled Tasks — LIVE (Dot v2, rule 5). The list comes from the
 * server (GET /api/tasks). Adding a task IS the one-time approval:
 * the full definition is shown here first, then it runs on its
 * schedule with zero prompts at run time. Turn any task off at any
 * time; deleting a task only removes the schedule. */
export default function ScheduledTasksPane({
  tasks,
  loading,
  loadError,
  onRetryTasks,
  onCreate,
  onToggle,
  onDelete,
  onRunNow,
}: {
  tasks: ScheduledTask[];
  loading: boolean;
  /** The last load failed — the pane shows the error empty (Retry),
   * never a bare "no tasks yet". */
  loadError: string;
  onRetryTasks: () => void;
  onCreate: (
    name: string,
    instruction: string,
    schedule_kind: string,
    schedule_value: string,
  ) => void;
  onToggle: (id: number, enabled: boolean) => void;
  onDelete: (id: number) => void;
  onRunNow: (id: number) => void;
}) {
  const [name, setName] = useState("");
  const [instruction, setInstruction] = useState("");
  const [kind, setKind] = useState("daily");
  const [dailyTime, setDailyTime] = useState("09:00");
  const [intervalMinutes, setIntervalMinutes] = useState("60");

  function whenLabel(t: ScheduledTask): string {
    if (t.schedule_kind === "daily") return `Every day at ${t.schedule_value}`;
    return `Every ${t.schedule_value} minute(s)`;
  }

  function add() {
    if (!name.trim() || !instruction.trim()) return;
    onCreate(
      name.trim(),
      instruction.trim(),
      kind,
      kind === "daily" ? dailyTime : intervalMinutes,
    );
    setName("");
    setInstruction("");
  }

  return (
    <div className="section-inner">
      <h2>Scheduled Tasks</h2>
      <p className="hint">
        Tasks Dot runs on a schedule. Adding a task is the approval — it
        runs on time without asking again. Turn any task off at any time.
      </p>
      <div className="form">
        <input
          id="new-task-name"
          value={name}
          onChange={(e) => setName(e.target.value)}
          placeholder="Task name — e.g. Morning proposal check"
        />
        <input
          value={instruction}
          onChange={(e) => setInstruction(e.target.value)}
          placeholder="What it does — e.g. Summarize new documents"
        />
        <div className="row">
          <select
            value={kind}
            onChange={(e) => setKind(e.target.value)}
            aria-label="Schedule kind"
          >
            <option value="daily">Every day at…</option>
            <option value="interval">Every … minutes</option>
          </select>
          {kind === "daily" ? (
            <input
              type="time"
              value={dailyTime}
              onChange={(e) => setDailyTime(e.target.value)}
              aria-label="Time of day"
            />
          ) : (
            <input
              type="number"
              min={1}
              value={intervalMinutes}
              onChange={(e) => setIntervalMinutes(e.target.value)}
              aria-label="Minutes between runs"
            />
          )}
        </div>
        <button
          onClick={add}
          disabled={!name.trim() || !instruction.trim()}
        >
          Add task — this is the approval
        </button>
      </div>
      {loading && <p className="hint">Loading…</p>}
      {loadError && !loading && (
        <EmptyState
          kind="error"
          title="Couldn’t load scheduled tasks."
          body={`The list failed to load (${loadError}). No task was changed — try again.`}
          onRetry={onRetryTasks}
        />
      )}
      {!loadError && tasks.length === 0 && !loading && (
        <EmptyState
          kind="first-use"
          title="No scheduled tasks yet."
          body="Add one above — it will run on its schedule without asking again. Adding the task is the approval."
          actionLabel="Add your first task"
          onAction={() => {
            document.getElementById("new-task-name")?.focus();
          }}
        />
      )}
      {tasks.map((t) => (
        <div key={t.id} className="card">
          <div className="task-row">
            <div className="task-meta">
              <b>{t.name}</b>
              <small>
                {t.instruction} · {whenLabel(t)}
              </small>
              <small>
                Last run: {t.last_run_at ? `${t.last_run_at} (${t.last_status || ""})` : "never"}
                {t.last_detail ? ` — ${t.last_detail}` : ""}
              </small>
            </div>
            <label className="sched-switch" title={t.enabled ? "Turn off" : "Turn on"}>
              <input
                type="checkbox"
                checked={t.enabled}
                onChange={() => onToggle(t.id, !t.enabled)}
                aria-label={`${t.enabled ? "Turn off" : "Turn on"} ${t.name}`}
              />
              <span className="sched-track" />
              <span className={`sched-word${t.enabled ? " on" : ""}`}>
                {t.enabled ? "On" : "Off"}
              </span>
            </label>
          </div>
          <div className="row">
            <button onClick={() => onRunNow(t.id)}>Run now</button>
            <button
              className="danger"
              onClick={() => onDelete(t.id)}
            >
              Delete
            </button>
          </div>
        </div>
      ))}
    </div>
  );
}
