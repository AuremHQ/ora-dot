import { useEffect, useRef, useState } from "react";

/** Forge progress popup (Teji, 2026-12-16).
 *
 * Gap milte hi forge khud shuru hota hai (forge_bridge), par user ko
 * dikhta hi nahi tha kitna bana, kitna baki. Ye chhota compact popup
 * top-middle me aata hai: stage + percent + bar. User chahe to
 * minimize (chhoti pill) / maximize (poori detail) toggle kare.
 * Finish par "✅ Successfully finished · tested · production ready"
 * emoji ke saath dikhta hai, phir popup aur msg dono khud vanish.
 * Fail par ❌ wajah ke saath, wo bhi thodi der me vanish — popup
 * kabhi screen par atka nahi rehta.
 *
 * Data: GET /api/forge/jobs har 2s poll (wahi loop jo chat se
 * shuru hota hai). Existing classes only, colours untouched —
 * bar currentColor se banti hai, nayi palette nahi. */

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
// Finish msg kitni der dikhe, phir vanish (Teji: popup + msg dono).
const SUCCESS_VANISH_MS = 6000;
const FAIL_VANISH_MS = 12000;
// Page reload ke baad purani finished job dobara na dikhe: sirf
// taaza finish (60s ke andar) wala msg aata hai.
const FRESH_DONE_SECONDS = 60;

function percent(job: ForgeJob): number {
  const p = job.progress_percent
    ?? (DONE.includes(job.status) ? 100 : 5);
  return Math.max(0, Math.min(100, Math.round(p)));
}

function stageLabel(job: ForgeJob): string {
  if (job.status === "registered") return "ho gaya";
  if (job.status === "awaiting_opt_in") return "approval baki hai";
  if (job.status === "failed") return "ruk gaya";
  if (job.status === "paused_yield") return "paused — tumhara turn pehle";
  return job.message || "forge chal raha hai";
}

export default function ForgeProgressPopup() {
  const [jobs, setJobs] = useState<ForgeJob[]>([]);
  const [minimized, setMinimized] = useState(false);
  // Vanish ho chuki job ids — dobara kabhi nahi dikhengi.
  const [vanished, setVanished] = useState<Set<string>>(new Set());
  const timers = useRef<Map<string, number>>(new Map());
  const lastJson = useRef("");

  useEffect(() => {
    let alive = true;
    const poll = () => {
      fetch("/api/forge/jobs")
        .then((r) => (r.ok ? r.json() : null))
        .then((d) => {
          if (!alive || !d) return;
          // Flicker fix: same jobs par har 2s rerender band.
          const next = d.jobs ?? [];
          const json = JSON.stringify(next);
          if (json === lastJson.current) return;
          lastJson.current = json;
          setJobs(next);
        })
        .catch(() => { /* popup chup rahe, chat kabhi na ruke */ });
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

  // Finish dikhte hi vanish timer: success 6s, fail 12s.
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
    ? `⚒️ Skill ban rahi hai · ${percent(active[0])}%`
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
          aria-label={minimized ? "Forge popup bada karo"
            : "Forge popup chhota karo"}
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
              Gap fill ho gaya, ab wo task start kar sakta hu.
            </p>
          ) : job.status === "awaiting_opt_in" ? (
            <p className="note" style={{ margin: 0 }}>
              ✅ Tested, gates pass — register ke liye tumhara
              approval baki hai{job.skill_name
                ? ` (${job.skill_name})` : ""}.
            </p>
          ) : DONE.includes(job.status) ? (
            <p className="note" style={{ margin: 0 }}>
              ❌ Skill nahi bani — {job.message}
            </p>
          ) : (
            <>
              <p className="note" style={{ margin: 0 }}>
                {stageLabel(job)} · {percent(job)}% ho gaya,{" "}
                {100 - percent(job)}% baki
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
