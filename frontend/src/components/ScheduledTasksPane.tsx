import { useMemo, useState } from "react";
import type {
  ScheduledDraft,
  ScheduledTask,
  TriggerEvent,
  WindowsSchedulerStatus,
} from "../api/client";
import EmptyState from "./EmptyState";

/** Triggers (Phase 2, Dot Automations) — the old Scheduled Tasks
 * pane, grown up. A trigger is a scheduled task with an event
 * source: time (the old scheduled tasks), email (fires when a
 * matching email arrives — Gmail polled every 15 min while Dot
 * is open), or webhook (fires when its loopback hook is called).
 *
 * Adding a trigger IS the one-time approval: the full definition
 * is shown here first, then it fires on its own with zero prompts.
 * A firing never publishes or sends — its output waits as a draft
 * and one short line lands in the bot's chat. Turn any trigger off
 * at any time (Pause); Undo dismisses its latest pending draft.
 * Deleting a trigger only removes the trigger.
 *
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
  onUndo,
  drafts = [],
  events = [],
  webhookSecret,
  onDismissWebhookSecret,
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
    trigger?: {
      trigger_kind?: string;
      event_match?: Record<string, string>;
    },
  ) => void;
  onToggle: (id: number, enabled: boolean) => void;
  onDelete: (id: number) => void;
  onRunNow: (id: number) => void;
  onUndo: (id: number) => void;
  drafts?: ScheduledDraft[];
  events?: TriggerEvent[];
  /** A webhook secret shown ONCE after creation — copy it now. */
  webhookSecret?: {
    taskName: string;
    path: string;
    secret: string;
  } | null;
  onDismissWebhookSecret?: () => void;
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
  const [filter, setFilter] = useState<
    "all" | "schedule" | "gmail" | "webhook"
  >("all");
  // Email-trigger form.
  const [emailName, setEmailName] = useState("");
  const [emailJob, setEmailJob] = useState("");
  const [emailFrom, setEmailFrom] = useState("");
  const [emailSubject, setEmailSubject] = useState("");
  // Webhook-trigger form.
  const [hookName, setHookName] = useState("");
  const [hookJob, setHookJob] = useState("");
  const [hookPath, setHookPath] = useState("");

  function triggerLabel(t: ScheduledTask): string {
    if (t.trigger_kind === "gmail") {
      const from = t.event_match.from_contains || "";
      const subject = t.event_match.subject_contains || "";
      return `When an email from ${from} arrives${
        subject ? ` with subject “${subject}”` : ""
      }`;
    }
    if (t.trigger_kind === "webhook") {
      return `When a webhook to /${t.event_match.path || ""} arrives`;
    }
    return whenLabel(t);
  }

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

  function addEmailTrigger() {
    if (!emailName.trim() || !emailJob.trim() || !emailFrom.trim())
      return;
    const match: Record<string, string> = {
      from_contains: emailFrom.trim(),
    };
    if (emailSubject.trim())
      match.subject_contains = emailSubject.trim();
    onCreate(emailName.trim(), emailJob.trim(), "interval", "15", {
      trigger_kind: "gmail",
      event_match: match,
    });
    setEmailName("");
    setEmailJob("");
    setEmailFrom("");
    setEmailSubject("");
  }

  function addWebhookTrigger() {
    if (!hookName.trim() || !hookJob.trim() || !hookPath.trim()) return;
    onCreate(hookName.trim(), hookJob.trim(), "interval", "15", {
      trigger_kind: "webhook",
      event_match: { path: hookPath.trim() },
    });
    setHookName("");
    setHookJob("");
    setHookPath("");
  }

  function addReminder() {
    if (!reminderText.trim() || !onCreateFromText) return;
    onCreateFromText(reminderText.trim());
    setReminderText("");
  }

  const digestTask = tasks.find((t) => t.task_type === "digest");

  // Calendar: the next 7 days of time-trigger fires, from the
  // server's next_run_at. Event triggers have no next time — they
  // fire on their event.
  const calendar = useMemo(() => {
    const days: { date: string; label: string; items: string[] }[] = [];
    const now = new Date();
    for (let i = 0; i < 7; i++) {
      const day = new Date(now);
      day.setDate(now.getDate() + i);
      const key = day.toISOString().slice(0, 10);
      days.push({
        date: key,
        label: day.toLocaleDateString(undefined, {
          weekday: "short",
          month: "short",
          day: "numeric",
        }),
        items: [],
      });
    }
    for (const t of tasks) {
      if (!t.enabled || !t.next_run_at) continue;
      const at = new Date(t.next_run_at);
      const key = at.toISOString().slice(0, 10);
      const day = days.find((d) => d.date === key);
      if (!day) continue;
      const time = at.toLocaleTimeString(undefined, {
        hour: "2-digit",
        minute: "2-digit",
      });
      day.items.push(`${time} — ${t.name}`);
    }
    return days.filter((d) => d.items.length > 0);
  }, [tasks]);

  const visibleTasks =
    filter === "all"
      ? tasks
      : tasks.filter((t) => t.trigger_kind === filter);

  const eventsByTrigger = useMemo(() => {
    const map = new Map<number, TriggerEvent[]>();
    for (const e of events) {
      const list = map.get(e.trigger_id) ?? [];
      list.push(e);
      map.set(e.trigger_id, list);
    }
    return map;
  }, [events]);

  return (
    <div className="section-inner">
      <h2>Triggers</h2>
      <p className="hint">
        Things Dot does on its own — on a time, when an email arrives,
        or when a webhook calls. Adding one is the approval: it fires
        without asking again. A firing never publishes or sends — its
        output waits as a draft, and one short line lands in the
        bot&apos;s chat. Turn any trigger off at any time.
      </p>
      {webhookSecret && (
        <div className="card">
          <div className="task-row">
            <div className="task-meta">
              <b>Webhook secret for {webhookSecret.taskName} — copy it now</b>
              <small>
                This secret is shown once and never again. The hook is{" "}
                <code>
                  POST {window.location.origin}/api/hooks/
                  {webhookSecret.path}
                </code>{" "}
                with header{" "}
                <code>X-Dot-Hook-Secret: {webhookSecret.secret}</code>.
                Loopback only — nothing outside this PC can call it.
              </small>
            </div>
          </div>
          <div className="row">
            <button onClick={() => onDismissWebhookSecret?.()}>
              I copied it
            </button>
          </div>
        </div>
      )}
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
          placeholder="Or type it in plain words — e.g. every weekday at 9, summarise my inbox"
          aria-label="Trigger in plain words"
        />
        <button
          onClick={addReminder}
          disabled={!reminderText.trim() || !onCreateFromText}
        >
          Add from words
        </button>
        <p className="hint">
          Understands tomorrow, next Friday, every weekday at 8, in 30
          minutes, every day at 7:30 — and kal / aaj / baje too. It
          also understands events: “when an email from Acme arrives,
          draft a reply” and “when a webhook to acme-order arrives,
          summarise it”.
        </p>
      </div>
      <div className="form">
        <input
          value={emailName}
          onChange={(e) => setEmailName(e.target.value)}
          placeholder="Email trigger name — e.g. Acme invoices"
          aria-label="Email trigger name"
        />
        <input
          value={emailJob}
          onChange={(e) => setEmailJob(e.target.value)}
          placeholder="What it does when the email arrives — e.g. Draft a reply"
          aria-label="Email trigger job"
        />
        <div className="row">
          <input
            value={emailFrom}
            onChange={(e) => setEmailFrom(e.target.value)}
            placeholder="From — e.g. acme@example.com"
            aria-label="Email sender to match"
          />
          <input
            value={emailSubject}
            onChange={(e) => setEmailSubject(e.target.value)}
            placeholder="Subject contains (optional)"
            aria-label="Email subject to match"
          />
        </div>
        <button
          onClick={addEmailTrigger}
          disabled={
            !emailName.trim() || !emailJob.trim() || !emailFrom.trim()
          }
        >
          Add email trigger — Gmail is checked every 15 minutes
        </button>
        <p className="hint">
          Needs Gmail connected and Dot open. A matching email fires
          the trigger once — the same email never fires twice.
        </p>
      </div>
      <div className="form">
        <input
          value={hookName}
          onChange={(e) => setHookName(e.target.value)}
          placeholder="Webhook trigger name — e.g. Acme orders"
          aria-label="Webhook trigger name"
        />
        <input
          value={hookJob}
          onChange={(e) => setHookJob(e.target.value)}
          placeholder="What it does when the hook is called — e.g. Summarise the order"
          aria-label="Webhook trigger job"
        />
        <input
          value={hookPath}
          onChange={(e) => setHookPath(e.target.value)}
          placeholder="Hook path — one slug, e.g. acme-order"
          aria-label="Webhook path"
        />
        <button
          onClick={addWebhookTrigger}
          disabled={
            !hookName.trim() || !hookJob.trim() || !hookPath.trim()
          }
        >
          Add webhook trigger — secret shown once
        </button>
        <p className="hint">
          The hook is loopback only: only this PC can call it, with
          the secret. It needs Dot open to fire.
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
              <small>
                Time triggers only — email and webhook triggers need
                Dot open to fire.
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
      {calendar.length > 0 && (
        <div>
          <h3>This week</h3>
          {calendar.map((day) => (
            <div key={day.date} className="card">
              <div className="task-row">
                <div className="task-meta">
                  <b>{day.label}</b>
                  {day.items.map((item) => (
                    <small key={item}>{item}</small>
                  ))}
                </div>
              </div>
            </div>
          ))}
        </div>
      )}
      {drafts.length > 0 && (
        <div>
          <h3>Drafts to review</h3>
          <p className="hint">
            Output from trigger runs. Nothing here was published or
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
          title="Couldn’t load triggers."
          body={`The list failed to load (${loadError}). No trigger was changed — try again.`}
          onRetry={onRetryTasks}
        />
      )}
      {!loadError && tasks.length === 0 && !loading && (
        <EmptyState
          kind="first-use"
          title="No triggers yet."
          body="Add one above — it will fire on its own without asking again. Adding the trigger is the approval."
          actionLabel="Add your first trigger"
          onAction={() => {
            document.getElementById("new-task-name")?.focus();
          }}
        />
      )}
      {tasks.length > 0 && (
        <div className="row" role="group" aria-label="Filter triggers">
          {(
            [
              ["all", "All"],
              ["schedule", "Scheduled"],
              ["gmail", "Email"],
              ["webhook", "Webhook"],
            ] as const
          ).map(([value, label]) => (
            <button
              key={value}
              onClick={() => setFilter(value)}
              aria-pressed={filter === value}
            >
              {label}
            </button>
          ))}
        </div>
      )}
      {visibleTasks.map((t) => (
        <div key={t.id} className="card">
          <div className="task-row">
            <div className="task-meta">
              <b>{t.name}</b>
              <small>
                {t.instruction} · {triggerLabel(t)}
              </small>
              {t.trigger_kind === "webhook" && (
                <small>
                  Hook: POST {window.location.origin}/api/hooks/
                  {t.event_match.path || ""} ·{" "}
                  {t.has_webhook_secret
                    ? "secret set"
                    : "no secret set"}
                </small>
              )}
              <small>
                Last run: {t.last_run_at ? `${t.last_run_at} (${t.last_status || ""})` : "never"}
                {t.last_detail ? ` — ${t.last_detail}` : ""}
              </small>
              {(eventsByTrigger.get(t.id) ?? [])
                .slice(0, 3)
                .map((e) => (
                  <small key={e.id}>
                    {e.source === "gmail" ? "Email" : "Webhook"} ·{" "}
                    {e.seen_at} · {e.run_status || "fired"}
                    {e.detail ? ` — ${e.detail}` : ""}
                  </small>
                ))}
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
            <button onClick={() => onUndo(t.id)}>Undo last run</button>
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
