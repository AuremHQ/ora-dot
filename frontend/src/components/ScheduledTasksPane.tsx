import { useState } from "react";
import type {
  ScheduledDraft,
  ScheduledTask,
  WindowsSchedulerStatus,
} from "../api/client";
import EmptyState from "./EmptyState";

/** Scheduled Tasks — LIVE (Dot v2, rule 5). The list comes from the
 * server (GET /api/tasks). Adding a task IS the one-time approval:
 * the full definition is shown here first, then it runs on its
 * schedule with zero prompts at run time. Turn any task off at any
 * time; deleting a task only removes the schedule.
 *
 * v2 scheduler extras (lane J): weekly + cron kinds in the form,
 * plain-words reminders ("remind me tomorrow at 9"), the morning
 * briefing (a digest task whose run waits as a draft), the drafts
 * list (7.10 — a scheduled run's output waits here; nothing in a
 * draft was ever published or sent), and Windows wake status (7.3).
 * The On/Off control is the native checkbox from main — the pill
 * switch is the UI lane's work, not this pane's. */
export default function ScheduledTasksPane({
  tasks,
  loading,
  loadError,
  onRetryTasks,
  onCreate,
  onToggle,
  onDelete,
  onRunNow,
  drafts = [],
  onCreateFromText,
  onCreateDigest,
  onReviewDraft,
  onDismissDraft,
  windowsStatus,
  onSyncWindows,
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
  drafts?: ScheduledDraft[];
  onCreateFromText?: (text: string) => void;
  onCreateDigest?: (time: string, days: string) => void;
  onReviewDraft?: (id: number) => void;
  onDismissDraft?: (id: number) => void;
  windowsStatus?: WindowsSchedulerStatus | null;
  onSyncWindows?: () => void;
}) {
  const [name, setName] = useState("");
  const [instruction, setInstruction] = useState("");
  const [kind, setKind] = useState("daily");
  const [dailyTime, setDailyTime] = useState("09:00");
  const [weeklyDay, setWeeklyDay] = useState("Mon");
  const [weeklyTime, setWeeklyTime] = useState("09:00");
  const [cronValue, setCronValue] = useState("0 9 * * 1-5");
  const [intervalMinutes, setIntervalMinutes] = useState("60");
  const [reminderText, setReminderText] = useState("");
  const [digestTime, setDigestTime] = useState("08:00");
  const [digestDays, setDigestDays] = useState("weekdays");

  function whenLabel(t: ScheduledTask): string {
    if (t.task_type === "digest") {
      if (t.schedule_kind === "daily")
        return `Morning briefing · every day at ${t.schedule_value}`;
      const parts = t.schedule_value.split(" ");
      const time =
        parts.length >= 2
          ? `${parts[1].padStart(2, "0")}:${parts[0].padStart(2, "0")}`
          : t.schedule_value;
      return `Morning briefing · weekdays at ${time}`;
    }
    if (t.schedule_kind === "daily")
      return `Every day at ${t.schedule_value}`;
    if (t.schedule_kind === "weekly")
      return `Every ${t.schedule_value}`;
    if (t.schedule_kind === "cron")
      return `On cron ${t.schedule_value}`;
    if (t.schedule_kind === "once")
      return `Once at ${t.schedule_value}`;
    return `Every ${t.schedule_value} minute(s)`;
  }

  function scheduleValue(): string {
    if (kind === "daily") return dailyTime;
    if (kind === "weekly") return `${weeklyDay} ${weeklyTime}`;
    if (kind === "cron") return cronValue.trim();
    return intervalMinutes;
  }

  function add() {
    if (!name.trim() || !instruction.trim()) return;
    onCreate(name.trim(), instruction.trim(), kind, scheduleValue());
    setName("");
    setInstruction("");
  }

  function addReminder() {
    if (!reminderText.trim() || !onCreateFromText) return;
    onCreateFromText(reminderText.trim());
    setReminderText("");
  }

  const digestTask = tasks.find((t) => t.task_type === "digest");

  return (
    <div className="section-inner">
      <h2>Scheduled Tasks</h2>
      <p className="hint">
        Tasks Dot runs on a schedule. Adding a task is the approval — it
        runs on time without asking again. Turn any task off at any time.
        Times are your PC&apos;s time, not UTC.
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
            <option value="weekly">Every week on…</option>
            <option value="cron">On a cron schedule…</option>
            <option value="interval">Every … minutes</option>
          </select>
          {kind === "daily" ? (
            <input
              type="time"
              value={dailyTime}
              onChange={(e) => setDailyTime(e.target.value)}
              aria-label="Time of day"
            />
          ) : kind === "weekly" ? (
            <>
              <select
                value={weeklyDay}
                onChange={(e) => setWeeklyDay(e.target.value)}
                aria-label="Weekday"
              >
                {["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"].map(
                  (d) => (
                    <option key={d} value={d}>
                      {d}
                    </option>
                  ),
                )}
              </select>
              <input
                type="time"
                value={weeklyTime}
                onChange={(e) => setWeeklyTime(e.target.value)}
                aria-label="Time of day"
              />
            </>
          ) : kind === "cron" ? (
            <input
              value={cronValue}
              onChange={(e) => setCronValue(e.target.value)}
              placeholder="0 9 * * 1-5"
              aria-label="Cron expression"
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
        {kind === "cron" && (
          <p className="hint">
            Cron is 5 fields: minute hour day month weekday — e.g.{" "}
            <code>0 9 * * 1-5</code> is weekdays at 9:00.
          </p>
        )}
        <button
          onClick={add}
          disabled={!name.trim() || !instruction.trim()}
        >
          Add task — this is the approval
        </button>
      </div>
      <div className="form">
        <input
          value={reminderText}
          onChange={(e) => setReminderText(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter") addReminder();
          }}
          placeholder="Or type it in plain words — e.g. remind me tomorrow at 9 to call Alex"
          aria-label="Reminder in plain words"
        />
        <button
          onClick={addReminder}
          disabled={!reminderText.trim() || !onCreateFromText}
        >
          Add from words
        </button>
        <p className="hint">
          Understands tomorrow, next Friday, every weekday at 8, in 30
          minutes, every day at 7:30 — and kal / aaj / baje too.
        </p>
      </div>
      <div className="card">
        <div className="task-row">
          <div className="task-meta">
            <b>Morning briefing</b>
            <small>
              {digestTask
                ? `Set up — ${whenLabel(digestTask)}. The briefing waits as a draft for you to read.`
                : "A short digest each morning — new documents, what is waiting, what is scheduled today. It waits as a draft; nothing is ever sent."}
            </small>
          </div>
        </div>
        {!digestTask && (
          <div className="row">
            <input
              type="time"
              value={digestTime}
              onChange={(e) => setDigestTime(e.target.value)}
              aria-label="Briefing time"
            />
            <select
              value={digestDays}
              onChange={(e) => setDigestDays(e.target.value)}
              aria-label="Briefing days"
            >
              <option value="weekdays">Weekdays</option>
              <option value="daily">Every day</option>
            </select>
            <button
              onClick={() => onCreateDigest?.(digestTime, digestDays)}
              disabled={!onCreateDigest}
            >
              Set up morning briefing
            </button>
          </div>
        )}
      </div>
      {windowsStatus && (
        <div className="card">
          <div className="task-row">
            <div className="task-meta">
              <b>Fire with the app closed</b>
              <small>
                {windowsStatus.supported
                  ? `${windowsStatus.windows_tasks.length} Windows task(s) registered for ${windowsStatus.enabled_tasks} enabled Dot task(s). Tasks wake the PC from sleep.`
                  : windowsStatus.reason ||
                    "Windows Task Scheduler is not available on this PC — tasks run while Dot is open."}
              </small>
            </div>
          </div>
          {windowsStatus.supported && (
            <div className="row">
              <button onClick={() => onSyncWindows?.()}>
                Sync Windows tasks
              </button>
            </div>
          )}
        </div>
      )}
      {drafts.length > 0 && (
        <div>
          <h3>Drafts to review</h3>
          <p className="hint">
            Output from scheduled runs. Nothing here was published or
            sent — anything a run wanted to post is listed as held, and
            dies with the draft if you dismiss it.
          </p>
          {drafts.map((d) => (
            <div key={d.id} className="card">
              <div className="task-row">
                <div className="task-meta">
                  <b>{d.title}</b>
                  <small>
                    Ran {d.run_at} · {d.status}
                  </small>
                  <p className="draft-content">{d.content}</p>
                  {d.held_actions.length > 0 && (
                    <small>
                      Held, never sent:{" "}
                      {d.held_actions.map((h) => h.what).join("; ")}
                    </small>
                  )}
                </div>
              </div>
              {d.status === "pending" && (
                <div className="row">
                  <button onClick={() => onReviewDraft?.(d.id)}>
                    Reviewed
                  </button>
                  <button
                    className="danger"
                    onClick={() => onDismissDraft?.(d.id)}
                  >
                    Dismiss
                  </button>
                </div>
              )}
            </div>
          ))}
        </div>
      )}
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
