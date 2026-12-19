import { useEffect, useRef, useState } from "react";

/** Fix Bot status card (Lane 2, 2026-12-17).
 *
 * When the fix bot catches an error the user should see it live
 * in the chat: "Fix bot: caught an error, fixing it" + live step
 * lines, then "fixed ✅" / "could not fix ❌" (with the reason),
 * then the card vanishes on its own. The same pattern as
 * ForgeProgressPopup: poll every 2s, minimize toggle, fresh events
 * only (60s), vanish in 6s on success / 12s on failure. Existing
 * classes only, colours untouched.
 *
 * Close (X) — Teji 2026-12-18 14:12: the user may not want this
 * on screen. X only hides the popup (the shown event ids are
 * dismissed locally, so the next poll does not bring them back);
 * it NEVER calls the backend, so the fix keeps running in the
 * background. A new event (new id) shows again.
 *
 * Live progress (Teji 2026-12-18 18:15): popup me stage + %
 * dikhna chahiye. % asal backend state se aata hai — stage
 * (caught 1/3, fixing/retrying 2/3, done 3/3) + retry pieces
 * ka measured done/total; time-based fake % kabhi nahi.
 * Elapsed time ts se tick hota hai, woh bhi sach hai.
 *
 * Draggable (Teji 2026-12-18 19:05): header/title pakad ke
 * mouse ya touch se popup kahin bhi le jao. X/minimize drag
 * se alag hain (unpar pointerdown drag shuru nahi karta).
 * Popup screen ke andar hi rehta hai (kinare par clamp).
 * Default jagah wahi purani (top:140, centered) jab tak
 * drag na ho.
 *
 * Waiting sach (Teji 2026-12-18 19:22): generic error pakda
 * gaya par auto-fix chal hi nahi raha (Sentinel fix job same
 * error repeat hone par banta hai, auto-fix switch bhi ON
 * hona chahiye) — popup 0% par latka "fixing it" jhooth tha.
 * Waiting event par %/bar nahi, wajah dikhti hai, aur woh
 * khud band ho jata hai. Purana backend latka "caught" bheje
 * to 60s baad yahi waiting sach dikhta hai.
 *
 * Data: GET /api/fix-bot/status -> {events:[{id,ts,updated_ts,
 * tool,title,step,status,detail,reason,stage_index,stage_total,
 * stage_label,progress_done,progress_total,progress_percent}]}
 * (owner-only backend). */

interface FixBotEvent {
  id: string;
  ts: number;
  updated_ts?: number;
  tool: string;
  title: string;
  step: string;
  status: string;
  detail: string;
  reason?: string;
  stage_index?: number;
  stage_total?: number;
  stage_label?: string;
  progress_done?: number;
  progress_total?: number;
  progress_percent?: number;
}

const ACTIVE = ["caught", "fixing", "retrying"];
const SUCCESS_VANISH_MS = 6000;
const FAIL_VANISH_MS = 12000;
const FRESH_SECONDS = 60;
// Active fix lamba chal sakta hai: 60s par popup gayab ho jata
// tha jabki fixing chal rahi thi. Active event updated_ts ke
// 15 min tak dikhta hai; terminal (fixed/failed) 60s fresh hi.
const ACTIVE_FRESH_SECONDS = 900;

const STAGE_FALLBACK: Record<string, [number, string]> = {
  caught: [1, "caught"],
  waiting: [1, "caught — waiting"],
  fixing: [2, "fixing"],
  retrying: [2, "retrying"],
  needs_approval: [2, "waiting for approval"],
  fixed: [3, "fixed"],
  could_not_fix: [3, "could not fix"],
};

/** Backend % mile to wahi; purana backend ho to status se wahi
 * stage formula (completed stages + measured pieces) — dono
 * asal state se, invented % nahi. */
function progressOf(ev: FixBotEvent) {
  const [fbIndex, fbLabel] = STAGE_FALLBACK[ev.status] ?? [2, "fixing"];
  const index = ev.stage_index ?? fbIndex;
  const total = ev.stage_total ?? 3;
  const label = ev.stage_label ?? fbLabel;
  const done = ev.progress_done ?? 0;
  const pieces = ev.progress_total ?? 0;
  let percent = ev.progress_percent;
  if (percent === undefined) {
    const frac = pieces > 0 && index === 2 ? done / pieces : 0;
    percent = index >= total
      ? 100
      : Math.round(((index - 1) + frac) / total * 100);
  }
  percent = Math.max(0, Math.min(100, percent));
  return { index, total, label, done, pieces, percent };
}

/** Asal state: waiting waisa hi; purana backend latka
 * "caught" bheje aur 60s se koi update na aaya ho to woh
 * fixing nahi hai — waiting sach dikhao, 0% latka nahi. */
function effectiveStatus(ev: FixBotEvent, nowSeconds: number): string {
  if (ev.status === "caught"
      && nowSeconds - (ev.updated_ts || ev.ts || nowSeconds) > 60) {
    return "waiting";
  }
  return ev.status;
}

function elapsedLabel(ts: number, nowSeconds: number): string {
  const s = Math.max(0, Math.floor(nowSeconds - (ts || nowSeconds)));
  if (s < 60) return `${s}s`;
  return `${Math.floor(s / 60)}m ${String(s % 60).padStart(2, "0")}s`;
}

function statusLine(ev: FixBotEvent, status: string): string {
  if (status === "waiting") {
    return "👀 caught an error — waiting, no auto-fix running yet";
  }
  if (ev.status === "fixed") return "✅ fixed";
  if (ev.status === "could_not_fix") {
    return `❌ could not fix${ev.detail ? ` — ${ev.detail}` : ""}`;
  }
  if (ev.status === "needs_approval") {
    return "⏸️ approval needed — it will continue once you give the GO";
  }
  if (ev.status === "retrying") return "🔁 trying again";
  if (ev.status === "caught") return "👀 caught an error, looking into it";
  return "🛠️ fixing it";
}

export default function FixBotCard({
  onOpenApprovals,
}: {
  // On needs_approval the user must not get stuck: the popup opens
  // the Approvals pane directly, where the card has GO/Deny
  // (approval #137 — Teji had asked where to give approval; the
  // popup had no button at all).
  onOpenApprovals?: () => void;
} = {}) {
  const [events, setEvents] = useState<FixBotEvent[]>([]);
  const [nowTick, setNowTick] = useState(() => Date.now() / 1000);
  const [minimized, setMinimized] = useState(false);
  const [vanished, setVanished] = useState<Set<string>>(new Set());
  const timers = useRef<Map<string, number>>(new Map());
  const lastJson = useRef("");
  // Drag: null = default jagah (top:140 centered). Drag ke
  // baad asal left/top px, screen ke andar clamp karke.
  const cardRef = useRef<HTMLDivElement | null>(null);
  const [pos, setPos] = useState<{ x: number; y: number } | null>(null);
  const [dragging, setDragging] = useState(false);
  const dragRef = useRef<{
    pointerId: number; dx: number; dy: number;
    width: number; height: number;
  } | null>(null);

  const clampPos = (x: number, y: number, w: number, h: number) => ({
    x: Math.max(0, Math.min(x, Math.max(0, window.innerWidth - w))),
    y: Math.max(0, Math.min(y, Math.max(0, window.innerHeight - h))),
  });

  const onDragStart = (e: React.PointerEvent<HTMLDivElement>) => {
    // X/minimize button par drag shuru nahi — click unka hai.
    if ((e.target as HTMLElement).closest("button")) return;
    const rect = cardRef.current?.getBoundingClientRect();
    if (!rect) return;
    dragRef.current = {
      pointerId: e.pointerId,
      dx: e.clientX - rect.left,
      dy: e.clientY - rect.top,
      width: rect.width,
      height: rect.height,
    };
    setDragging(true);
    try {
      e.currentTarget.setPointerCapture(e.pointerId);
    } catch { /* purana browser: capture na mile to bhi drag chalega */ }
  };

  const onDragMove = (e: React.PointerEvent<HTMLDivElement>) => {
    const d = dragRef.current;
    if (!d || e.pointerId !== d.pointerId) return;
    setPos(clampPos(
      e.clientX - d.dx, e.clientY - d.dy, d.width, d.height));
  };

  const onDragEnd = (e: React.PointerEvent<HTMLDivElement>) => {
    if (dragRef.current?.pointerId !== e.pointerId) return;
    dragRef.current = null;
    setDragging(false);
  };

  // Window chhota ho jaye ya card bada (minimize khule) to
  // popup screen ke andar wapas kheench lo.
  useEffect(() => {
    if (!pos) return;
    const reclamp = () => {
      const rect = cardRef.current?.getBoundingClientRect();
      if (!rect) return;
      setPos((prev) => (prev
        ? clampPos(prev.x, prev.y, rect.width, rect.height)
        : prev));
    };
    reclamp();
    window.addEventListener("resize", reclamp);
    return () => window.removeEventListener("resize", reclamp);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [minimized, pos === null]);

  useEffect(() => {
    let alive = true;
    const poll = () => {
      fetch("/api/fix-bot/status")
        .then((r) => (r.ok ? r.json() : null))
        .then((d) => {
          if (!alive || !d) return;
          // Flicker fix: setting a new array every 2s rerendered
          // the card for no reason; same data = no update.
          const next = d.events ?? [];
          const json = JSON.stringify(next);
          if (json === lastJson.current) return;
          lastJson.current = json;
          setEvents(next);
        })
        .catch(() => { /* the card stays quiet, the chat never stops */ });
    };
    poll();
    const id = window.setInterval(poll, 2000);
    return () => {
      alive = false;
      window.clearInterval(id);
    };
  }, []);

  // Elapsed time har second tick kare (poll 2s ka hai, par
  // samay sach me badhta dikhe — progress fake nahi, ghadi asli).
  useEffect(() => {
    const id = window.setInterval(
      () => setNowTick(Date.now() / 1000), 1000);
    return () => window.clearInterval(id);
  }, []);

  const nowSeconds = nowTick;
  const visible = events.filter((ev) => {
    if (vanished.has(ev.id)) return false;
    const age = nowSeconds - (ev.updated_ts || ev.ts || 0);
    const status = effectiveStatus(ev, nowSeconds);
    const active = (ACTIVE.includes(status) && status !== "caught")
      || status === "needs_approval";
    return age <= (active ? ACTIVE_FRESH_SECONDS : FRESH_SECONDS);
  });

  // Vanish timer as soon as a terminal state shows: success 6s, fail 12s.
  useEffect(() => {
    for (const ev of visible) {
      const status = effectiveStatus(ev, nowSeconds);
      if (status !== "fixed" && status !== "could_not_fix"
          && status !== "waiting") {
        continue;
      }
      if (timers.current.has(ev.id)) continue;
      const wait = status === "fixed"
        ? SUCCESS_VANISH_MS : FAIL_VANISH_MS;
      const t = window.setTimeout(() => {
        setVanished((prev) => new Set(prev).add(ev.id));
        timers.current.delete(ev.id);
      }, wait);
      timers.current.set(ev.id, t);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [visible.map((e) => e.id + e.status).join(",")]);

  if (visible.length === 0) return null;

  const statuses = visible.map((e) => effectiveStatus(e, nowSeconds));
  const hasActive = statuses.some(
    (st) => st === "fixing" || st === "retrying");
  const hasApproval = statuses.some((st) => st === "needs_approval");
  const hasWaiting = statuses.some(
    (st) => st === "waiting" || st === "caught");
  const headline = hasActive
    ? "Fix bot: caught an error, fixing it"
    : hasApproval
      ? "Fix bot: approval needed"
      : hasWaiting
        ? "Fix bot: caught an error"
        : visible[0].status === "fixed"
          ? "Fix bot: fixed ✅"
          : "Fix bot: could not fix ❌";

  return (
    <div
      ref={cardRef}
      className="approval"
      role="status"
      aria-live="polite"
      aria-label="Fix bot status"
      style={{
        position: "fixed",
        // Below the forge popup (top:12) — at the same spot the two
        // texts overlapped (Teji video 2026-12-17).
        top: pos ? pos.y : 140,
        // left/right 0 + auto margin: har screen width par
        // centered aur viewport ke andar (translateX
        // centering animation se toot sakta tha).
        left: pos ? pos.x : 0,
        right: pos ? "auto" : 0,
        zIndex: 9998,
        width: minimized ? "auto" : "min(92vw, 380px)",
        maxWidth: "92vw",
        padding: minimized ? "6px 10px" : "10px 12px",
        marginTop: 0,
        marginBottom: 0,
        marginLeft: pos ? 0 : "auto",
        marginRight: pos ? 0 : "auto",
        maxHeight: "calc(100dvh - 24px)",
        overflowY: "auto",
        // 390px phone par padding width ke andar rahe, bahar nahi.
        boxSizing: "border-box",
      }}
    >
      <div
        data-testid="fixbot-drag-handle"
        title="Drag to move"
        onPointerDown={onDragStart}
        onPointerMove={onDragMove}
        onPointerUp={onDragEnd}
        onPointerCancel={onDragEnd}
        style={{
          display: "flex", alignItems: "center",
          justifyContent: "space-between", gap: 8,
          cursor: dragging ? "grabbing" : "grab",
          // Touch drag par page scroll na ho (mobile).
          touchAction: "none",
          userSelect: "none",
        }}
      >
        <strong style={{ fontSize: 13, whiteSpace: "nowrap",
          overflow: "hidden", textOverflow: "ellipsis" }}>
          {headline}
          {minimized && visible[0]
            && effectiveStatus(visible[0], nowSeconds) !== "waiting"
            ? ` · ${progressOf(visible[0]).percent}%` : ""}
        </strong>
        <span style={{ display: "flex", gap: 4, flexShrink: 0 }}>
          <button
            type="button"
            className="ghost"
            aria-label={minimized ? "Make the fix bot card bigger"
              : "Make the fix bot card smaller"}
            aria-expanded={!minimized}
            onClick={() => setMinimized((m) => !m)}
            style={{ padding: "2px 8px", lineHeight: 1 }}
          >
            {minimized ? "▾" : "▴"}
          </button>
          <button
            type="button"
            className="ghost"
            aria-label="Close the fix bot popup — fixing continues"
            title="Close — fixing continues in the background"
            onClick={() => setVanished((prev) => {
              const next = new Set(prev);
              for (const ev of visible) next.add(ev.id);
              return next;
            })}
            style={{ padding: "2px 8px", lineHeight: 1 }}
          >
            ✕
          </button>
        </span>
      </div>

      {!minimized && (hasActive || hasApproval) ? (
        <p className="note" style={{ margin: "4px 0 0" }}>
          You can close this with ✕ — fixing continues in the
          background.
        </p>
      ) : null}
      {!minimized && hasWaiting && !hasActive ? (
        <p className="note" style={{ margin: "4px 0 0" }}>
          Nothing is being fixed right now — this will close
          on its own.
        </p>
      ) : null}

      {!minimized && visible.map((ev) => {
        const status = effectiveStatus(ev, nowSeconds);
        const waiting = status === "waiting";
        const staleActive = (status === "fixing"
          || status === "retrying")
          && nowSeconds - (ev.updated_ts || ev.ts || nowSeconds) > 180;
        return (
        <div key={ev.id} style={{ marginTop: 8 }}>
          <p className="note" style={{ margin: 0 }}>
            {ev.title ? <><strong>{ev.title}</strong><br /></> : null}
            {statusLine(ev, status)}
            {!waiting && ev.step ? <><br />{ev.step}</> : null}
            {waiting && ev.reason ? <><br />{ev.reason}</> : null}
            {waiting && !ev.reason ? (
              <><br />No auto-fix is running for this error yet.
              Sentinel starts a fix job after the same error
              repeats, and its auto-fix switch must be on.</>
            ) : null}
            {staleActive ? (
              <><br />No update for{" "}
              {elapsedLabel(ev.updated_ts || ev.ts, nowSeconds)}
              {" "}— it may be stuck.</>
            ) : null}
          </p>
          {waiting ? (
            <p className="note" style={{ margin: "4px 0 0" }}>
              Stage 1 of 3 · caught — waiting ·{" "}
              {elapsedLabel(ev.ts, nowSeconds)}
            </p>
          ) : (() => {
            const pr = progressOf(ev);
            return (
              <>
                <p
                  className="note"
                  style={{
                    margin: "4px 0 0", display: "flex",
                    flexWrap: "wrap", gap: "2px 8px",
                    minWidth: 0, overflowWrap: "anywhere",
                  }}
                >
                  <span>
                    Stage {pr.index} of {pr.total} · {pr.label}
                    {pr.pieces > 0
                      ? ` · ${pr.done} of ${pr.pieces} steps` : ""}
                  </span>
                  <span>
                    {pr.percent}% · {elapsedLabel(ev.ts, nowSeconds)}
                  </span>
                </p>
                <div
                  role="progressbar"
                  aria-label={`Fix progress stage ${pr.index} of ${pr.total}`}
                  aria-valuemin={0}
                  aria-valuemax={100}
                  aria-valuenow={pr.percent}
                  style={{
                    height: 6, borderRadius: 3, marginTop: 6,
                    border: "1px solid currentColor", opacity: 0.9,
                    overflow: "hidden", maxWidth: "100%",
                  }}
                >
                  <div
                    style={{
                      height: "100%",
                      width: `${pr.percent}%`,
                      background: "currentColor",
                      transition: "width 0.6s ease",
                    }}
                  />
                </div>
              </>
            );
          })()}
          {ev.status === "needs_approval" && onOpenApprovals ? (
            <button
              type="button"
              className="ghost"
              onClick={onOpenApprovals}
              style={{ marginTop: 6, padding: "4px 10px" }}
            >
              Open Approvals — give the GO there
            </button>
          ) : null}
        </div>
        );
      })}
    </div>
  );
}
