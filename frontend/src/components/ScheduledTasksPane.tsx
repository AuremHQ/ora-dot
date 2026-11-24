import { useState } from "react";

interface LocalTask {
  id: number;
  name: string;
  what: string;
  when: string;
  enabled: boolean;
}

/** Scheduled Tasks — PLANNED, not built. Fully designed: list, plain-
 * word schedule, on/off switch, add form, delete. Tasks added here
 * live only in this browser session and are NOT scheduled — the note
 * on the screen says so. */
export default function ScheduledTasksPane() {
  const [tasks, setTasks] = useState<LocalTask[]>([]);
  const [name, setName] = useState("");
  const [what, setWhat] = useState("");
  const [when, setWhen] = useState("Every day at 9:00 AM");
  const [nextId, setNextId] = useState(1);

  function add() {
    if (!name.trim()) return;
    setTasks((t) => [
      ...t,
      { id: nextId, name: name.trim(), what: what.trim(), when, enabled: true },
    ]);
    setNextId((n) => n + 1);
    setName("");
    setWhat("");
  }

  return (
    <div className="section-inner">
      <h2>Scheduled Tasks</h2>
      <p className="hint">
        Tasks Dot runs on a schedule. Turn any task off at any time.
      </p>
      <div className="planned-note">
        <b>PLANNED — design preview.</b> Scheduled tasks are not built yet.
        Tasks added here live only in this browser session and are not
        scheduled to run.
      </div>
      <div className="form">
        <input
          value={name}
          onChange={(e) => setName(e.target.value)}
          placeholder="Task name — e.g. Morning proposal check"
        />
        <input
          value={what}
          onChange={(e) => setWhat(e.target.value)}
          placeholder="What it does — e.g. Summarize new documents"
        />
        <input
          value={when}
          onChange={(e) => setWhen(e.target.value)}
          placeholder="When — e.g. Every day at 9:00 AM"
        />
        <button onClick={add} disabled={!name.trim()}>
          Add task
        </button>
      </div>
      {tasks.length === 0 && (
        <div className="empty">
          No scheduled tasks yet. Add one above — it will show here as a
          preview, marked “Not scheduled yet”.
        </div>
      )}
      {tasks.map((t) => (
        <div key={t.id} className="card">
          <div className="task-row">
            <div className="task-meta">
              <b>{t.name}</b>
              <small>
                {t.what || "No description"} · {t.when}
              </small>
              <small>Last run: never · Not scheduled yet — PLANNED</small>
            </div>
            <label className="switch">
              <input
                type="checkbox"
                checked={t.enabled}
                onChange={() =>
                  setTasks((all) =>
                    all.map((x) => (x.id === t.id ? { ...x, enabled: !x.enabled } : x)),
                  )
                }
              />
              {t.enabled ? "On" : "Off"}
            </label>
          </div>
          <div className="row">
            <button
              className="danger"
              onClick={() => setTasks((all) => all.filter((x) => x.id !== t.id))}
            >
              Delete
            </button>
          </div>
        </div>
      ))}
    </div>
  );
}
