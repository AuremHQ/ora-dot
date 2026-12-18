import { useEffect, useRef, useState } from "react";

/** Forge progress popup (Teji, 2026-12-16).
 *
 * As soon as a gap is found the forge starts on its own
 * (forge_bridge), but the user could not see how much was built
 * and how much was left. This small compact popup appears
 * top-middle: stage + percent + bar. The user can toggle minimize
 * (small pill) / maximize (full detail). On finish "✅ Successfully
 * finished · tested · production ready" shows with emoji, then
 * both popup and msg vanish on their own. On failure ❌ with the
 * reason, also vanishing after a little while — the popup never
 * stays stuck on screen.
 *
 * Data: GET /api/forge/jobs polled every 2s (the same loop that
 * starts from the chat). Existing classes only, colours untouched
 * — the bar is made from currentColor, no new palette. */

interface ForgeJob {
  id: string;
  gap_id: string;
  description: string;
  status: string;
  stage?: string;
  progress_percent?: number;
  model_calls: number;
  message: string;
  skill_name: string;
  updated_at: number;
}

const ACTIVE = ["queued", "running", "paused_yield"];
const DONE = ["registered", "awaiting_opt_in", "failed",
  "aborted_restart"];
// How long the finish msg shows, then vanishes (Teji: popup + msg both).
const SUCCESS_VANISH_MS = 6000;
const FAIL_VANISH_MS = 12000;
// An old finished job must not show again after a page reload:
// only a fresh finish (within 60s) msg appears.
const FRESH_DONE_SECONDS = 60;

function percent(job: ForgeJob): number {
  const p = job.progress_percent
    ?? (DONE.includes(job.status) ? 100 : 5);
  return Math.max(0, Math.min(100, Math.round(p)));
}

function stageLabel(job: ForgeJob): string {
  if (job.status === "registered") return "done";
  if (job.status === "awaiting_opt_in") return "approval pending";
  if (job.status === "failed") return "stopped";
  if (job.status === "paused_yield") return "paused — your turn first";
  return job.message || "forge is running";
}

export default function ForgeProgressPopup() {
  const [jobs, setJobs] = useState<ForgeJob[]>([]);
  const [minimized, setMinimized] = useState(false);
  // Job ids that have vanished — they never show again.
  const [vanished, setVanished] = useState<Set<string>>(new Set());
  const timers = useRef<Map<string, number>>(new Map());

  useEffect(() => {
    let alive = true;
    const poll = () => {
      fetch("/api/forge/jobs")
        .then((r) => (r.ok ? r.json() : null))
        .then((d) => {
          if (alive && d) setJobs(d.jobs ?? []);
        })
        .catch(() => { /* the popup stays quiet, the chat never stops */ });
    };
    poll();
    const id = window.setInterval(poll, 2000);
    return () => {
      alive = false;
      window.clearInterval(id);
    };
  }, []);

  const nowSeconds = Date.now() / 1000;
  const visible = jobs.filter((job) => {
    if (vanished.has(job.id)) return false;
    if (ACTIVE.includes(job.status)) return true;
    if (!DONE.includes(job.status)) return false;
    return nowSeconds - (job.updated_at || 0) <= FRESH_DONE_SECONDS;
  });

  // Vanish timer as soon as a finish shows: success 6s, fail 12s.
  useEffect(() => {
    for (const job of visible) {
      if (!DONE.includes(job.status)) continue;
      if (timers.current.has(job.id)) continue;
      const wait = job.status === "failed" || job.status === "aborted_restart"
        ? FAIL_VANISH_MS : SUCCESS_VANISH_MS;
      const t = window.setTimeout(() => {
        setVanished((prev) => new Set(prev).add(job.id));
        timers.current.delete(job.id);
      }, wait);
      timers.current.set(job.id, t);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [visible.map((j) => j.id + j.status).join(",")]);

  if (visible.length === 0) return null;

  const active = visible.filter((j) => ACTIVE.includes(j.status));
  const headline = active.length > 0
    ? `⚒️ Building a skill · ${percent(active[0])}%`
    : visible[0].status === "registered"
      ? "✅ Successfully finished"
      : "⚒️ Forge update";

  return (
    <div
      className="approval"
      role="status"
      aria-live="polite"
      aria-label="Forge progress"
      style={{
        position: "fixed",
        top: 12,
        // left/right 0 + auto margin: har screen width par
        // centered aur viewport ke andar (translateX
        // centering animation se toot sakta tha).
        left: 0,
        right: 0,
        zIndex: 9999,
        width: minimized ? "auto" : "min(92vw, 380px)",
        maxWidth: "92vw",
        padding: minimized ? "6px 10px" : "10px 12px",
        marginTop: 0,
        marginBottom: 0,
        marginLeft: "auto",
        marginRight: "auto",
        maxHeight: "calc(100dvh - 24px)",
        overflowY: "auto",
      }}
    >
      <div
        style={{
          display: "flex", alignItems: "center",
          justifyContent: "space-between", gap: 8,
        }}
      >
        <strong style={{ fontSize: 13, whiteSpace: "nowrap",
          overflow: "hidden", textOverflow: "ellipsis" }}>
          {headline}
          {visible.length > 1 ? ` · ${visible.length} jobs` : ""}
        </strong>
        <button
          type="button"
          className="ghost"
          aria-label={minimized ? "Make the forge popup bigger"
            : "Make the forge popup smaller"}
          aria-expanded={!minimized}
          onClick={() => setMinimized((m) => !m)}
          style={{ padding: "2px 8px", lineHeight: 1 }}
        >
          {minimized ? "▾" : "▴"}
        </button>
      </div>

      {!minimized && visible.map((job) => (
        <div key={job.id} style={{ marginTop: 8 }}>
          {job.status === "registered" ? (
            <p className="note" style={{ margin: 0 }}>
              ✅ Successfully finished · tested · production ready
              {job.skill_name ? ` — ${job.skill_name}` : ""} 🎉
              <br />
              The gap is filled, now I can start that task.
            </p>
          ) : job.status === "awaiting_opt_in" ? (
            <p className="note" style={{ margin: 0 }}>
              ✅ Tested, gates pass — your approval to register
              is pending{job.skill_name
                ? ` (${job.skill_name})` : ""}.
            </p>
          ) : DONE.includes(job.status) ? (
            <p className="note" style={{ margin: 0 }}>
              ❌ The skill was not built — {job.message}
            </p>
          ) : (
            <>
              <p className="note" style={{ margin: 0 }}>
                {stageLabel(job)} · {percent(job)}% done,{" "}
                {100 - percent(job)}% left
                {job.model_calls > 0
                  ? ` · try ${job.model_calls}` : ""}
              </p>
              <div
                aria-hidden="true"
                style={{
                  height: 6, borderRadius: 3, marginTop: 6,
                  border: "1px solid currentColor", opacity: 0.9,
                  overflow: "hidden",
                }}
              >
                <div
                  style={{
                    height: "100%",
                    width: `${percent(job)}%`,
                    background: "currentColor",
                    transition: "width 0.6s ease",
                  }}
                />
              </div>
            </>
          )}
        </div>
      ))}
    </div>
  );
}
