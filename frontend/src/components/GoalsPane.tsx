// Sidebar v3 chunk 2a: the Goals page (Settings > Automation).
//
// Shows what the goal runner (Phase A), its guardrails (Phase B) and
// the three skills built on it do: C build a website, D answer
// customers (drafts first, each send needs an approval card), E draft
// an ad plan (a draft only: no spend, no launch). Everything here
// calls the endpoints that already exist; the only new one is the
// read-only list. Every state is shown: loading, empty, error.

import { useCallback, useEffect, useRef, useState } from "react";
import { api, type GoalSummary } from "../api/client";

const POLL_MS = 3000;

type Skill = "website" | "customers" | "ads";

function newGoalId(prefix: string): string {
  const t = new Date().toISOString().replace(/[-:T.Z]/g, "").slice(0, 14);
  return `${prefix}-${t}`;
}

function statusLabel(g: GoalSummary): string {
  if (g.interrupted) return "interrupted (app closed while it ran)";
  if (g.status === "paused" && g.question) return "waiting for your answer";
  if (g.status === "paused") return "paused";
  return g.status || "unknown";
}

export default function GoalsPane() {
  const [goals, setGoals] = useState<GoalSummary[] | null>(null);
  const [error, setError] = useState("");
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState("");
  const [answer, setAnswer] = useState("");
  const [skill, setSkill] = useState<Skill>("website");
  const [siteDir, setSiteDir] = useState("");
  const [brief, setBrief] = useState("");
  const [platform, setPlatform] = useState("google");
  const [maxMails, setMaxMails] = useState("5");
  const alive = useRef(true);

  const load = useCallback(async () => {
    try {
      const r = await api.goals.list();
      if (!alive.current) return;
      setGoals(r.goals);
      setError("");
    } catch (e) {
      if (alive.current) setError(String(e));
    }
  }, []);

  useEffect(() => {
    alive.current = true;
    void load();
    return () => {
      alive.current = false;
    };
  }, [load]);

  const active = goals?.find((g) => g.active) ?? null;
  useEffect(() => {
    if (!active) return;
    const t = setInterval(() => void load(), POLL_MS);
    return () => clearInterval(t);
  }, [active, load]);

  async function act(label: string, fn: () => Promise<{ ok: boolean; error?: string }>) {
    setBusy(label);
    setNote("");
    try {
      const r = await fn();
      if (!r.ok) setNote(r.error || "That did not work.");
    } catch (e) {
      setNote(String(e));
    } finally {
      setBusy("");
      void load();
    }
  }

  async function start() {
    const text = brief.trim();
    if (skill !== "customers" && !text) {
      setNote("Write what you want first.");
      return;
    }
    if (skill !== "customers" && !siteDir.trim()) {
      setNote("Pick a folder inside your work folder.");
      return;
    }
    if (skill === "website") {
      await act("start", () =>
        api.goals.startWebsite({ goal_id: newGoalId("site"), site_dir: siteDir.trim(), brief: text }),
      );
    } else if (skill === "ads") {
      await act("start", () =>
        api.goals.startAds({ goal_id: newGoalId("ads"), out_dir: siteDir.trim(), brief: text, platform }),
      );
    } else {
      const n = Math.max(1, Math.min(5, parseInt(maxMails, 10) || 5));
      await act("start", () =>
        api.goals.startCustomers({ goal_id: newGoalId("mail"), max_mails: n }),
      );
    }
  }

  return (
    <div className="goals-pane" data-testid="goals-pane">
      <h2 id="settings.automation.goals">Goals</h2>
      <p className="note">
        Give Dot a bigger job and it works through it step by step. It
        checks its own work, stops when it needs you, and anything that
        leaves your computer waits on an approval card.
      </p>

      {error && (
        <p className="note" role="alert">
          Could not load goals: {error}{" "}
          <button type="button" className="btn btn-sm" onClick={() => void load()}>
            Retry
          </button>
        </p>
      )}
      {note && (
        <p className="note" role="status">
          {note}
        </p>
      )}

      {goals === null && !error && <p className="note">Loading goals…</p>}

      {active && (
        <section aria-label="Running goal" className="card">
          <h3>Running now</h3>
          <p>
            <b>{active.title}</b>
          </p>
          <p className="note">
            Step {Math.min(active.current_step + 1, Math.max(active.steps_total, 1))} of{" "}
            {active.steps_total} · {statusLabel(active)} · {active.budget_used.steps}/
            {active.budget.max_steps} actions · {active.budget_used.minutes.toFixed(1)}/
            {active.budget.max_minutes} min
          </p>
          {active.question && (
            <div>
              <p>{active.question}</p>
              <input
                aria-label="Your answer"
                value={answer}
                onChange={(e) => setAnswer(e.target.value)}
              />{" "}
              <button
                type="button"
                className="btn btn-sm primary"
                disabled={!answer.trim() || busy === "answer"}
                onClick={() =>
                  void act("answer", async () => {
                    const r = await api.goals.answer(answer.trim());
                    if (r.ok) setAnswer("");
                    return r;
                  })
                }
              >
                Send answer
              </button>
            </div>
          )}
          <button
            type="button"
            className="btn btn-sm"
            disabled={busy === "stop"}
            onClick={() => void act("stop", () => api.goals.stop())}
          >
            Stop
          </button>{" "}
          <span className="note">Stop ends it at the next safe point; nothing is undone.</span>
        </section>
      )}

      <section aria-label="Start a goal" className="card">
        <h3>Start a goal</h3>
        {active ? (
          <p className="note">One goal runs at a time. Start the next one when this one ends.</p>
        ) : (
          <>
            <label>
              What kind of job?{" "}
              <select value={skill} onChange={(e) => setSkill(e.target.value as Skill)}>
                <option value="website">Build a website</option>
                <option value="customers">Answer customer email (drafts, you approve each send)</option>
                <option value="ads">Draft an ad plan (no spend, no launch)</option>
              </select>
            </label>
            {skill !== "customers" && (
              <>
                <p>
                  <label>
                    Folder (inside your work folder){" "}
                    <input value={siteDir} onChange={(e) => setSiteDir(e.target.value)} placeholder="my-site" />
                  </label>
                </p>
                {skill === "ads" && (
                  <p>
                    <label>
                      Platform{" "}
                      <select value={platform} onChange={(e) => setPlatform(e.target.value)}>
                        <option value="google">Google Ads</option>
                        <option value="meta">Meta Ads</option>
                      </select>
                    </label>
                  </p>
                )}
                <p>
                  <label>
                    What do you want?{" "}
                    <textarea rows={3} value={brief} onChange={(e) => setBrief(e.target.value)} />
                  </label>
                </p>
              </>
            )}
            {skill === "customers" && (
              <p>
                <label>
                  How many unread mails (1–5){" "}
                  <input
                    type="number"
                    min={1}
                    max={5}
                    value={maxMails}
                    onChange={(e) => setMaxMails(e.target.value)}
                  />
                </label>
              </p>
            )}
            <button
              type="button"
              className="btn btn-sm primary"
              disabled={busy === "start"}
              onClick={() => void start()}
            >
              Start
            </button>
          </>
        )}
      </section>

      <section aria-label="Recent goals" className="card">
        <h3>Recent goals</h3>
        {goals && goals.length === 0 && (
          <p className="note">No goals yet. Start one above, or ask Dot in the chat.</p>
        )}
        {goals && goals.length > 0 && (
          <ul>
            {goals.map((g) => (
              <li key={g.goal_id} data-testid="goal-row">
                <b>{g.title || g.goal_id}</b> — {statusLabel(g)}
                {g.fail_reason ? ` · ${g.fail_reason}` : ""}
                <span className="note">
                  {" "}
                  · step {Math.min(g.current_step, g.steps_total)}/{g.steps_total}
                </span>{" "}
                {(g.status === "paused" || g.interrupted) && !g.active && !active && (
                  <button
                    type="button"
                    className="btn btn-sm"
                    disabled={busy === `resume-${g.goal_id}`}
                    onClick={() => void act(`resume-${g.goal_id}`, () => api.goals.resume(g.goal_id))}
                  >
                    Resume
                  </button>
                )}
              </li>
            ))}
          </ul>
        )}
      </section>

      <p className="note">Source: goal runner + guardrails (spend caps and scope are set in Permissions).</p>
    </div>
  );
}
