import { useEffect, useRef, useState } from "react";

/** Fix Bot status card (Lane 2, 2026-12-17).
 *
 * Fix bot error pakadta hai to user ko chat me live dikhna chahiye:
 * "Fix bot: error pakda, fix kar raha hai" + live step lines, phir
 * "fix ho gaya ✅" / "fix nahi ho paya ❌" (wajah ke saath), phir
 * card khud vanish. ForgeProgressPopup wala hi pattern: har 2s
 * poll, minimize toggle, fresh events only (60s), success 6s /
 * fail 12s me vanish. Existing classes only, colours untouched.
 *
 * Data: GET /api/fix-bot/status -> {events:[{id,ts,tool,title,
 * step,status,detail}]} (owner-only backend). */

interface FixBotEvent {
  id: string;
  ts: number;
  tool: string;
  title: string;
  step: string;
  status: string;
  detail: string;
}

const ACTIVE = ["caught", "fixing", "retrying"];
const SUCCESS_VANISH_MS = 6000;
const FAIL_VANISH_MS = 12000;
const FRESH_SECONDS = 60;

function statusLine(ev: FixBotEvent): string {
  if (ev.status === "fixed") return "✅ fix ho gaya";
  if (ev.status === "could_not_fix") {
    return `❌ fix nahi ho paya${ev.detail ? ` — ${ev.detail}` : ""}`;
  }
  if (ev.status === "needs_approval") {
    return "⏸️ approval chahiye — tumhara GO mile to aage badhega";
  }
  if (ev.status === "retrying") return "🔁 dobara try kar raha hai";
  if (ev.status === "caught") return "👀 error pakda, dekh raha hai";
  return "🛠️ fix kar raha hai";
}

export default function FixBotCard({
  onOpenApprovals,
}: {
  // needs_approval par user atke nahi: popup se seedha Approvals
  // pane khule jahan card par GO/Deny milta hai (approval #137 —
  // Teji ne pucha tha approval kahan du, popup me button hi nahi tha).
  onOpenApprovals?: () => void;
} = {}) {
  const [events, setEvents] = useState<FixBotEvent[]>([]);
  const [minimized, setMinimized] = useState(false);
  const [vanished, setVanished] = useState<Set<string>>(new Set());
  const timers = useRef<Map<string, number>>(new Map());
  const lastJson = useRef("");

  useEffect(() => {
    let alive = true;
    const poll = () => {
      fetch("/api/fix-bot/status")
        .then((r) => (r.ok ? r.json() : null))
        .then((d) => {
          if (!alive || !d) return;
          // Flicker fix: har 2s naya array set karne se card bina
          // wajah rerender hota tha; same data = koi update nahi.
          const next = d.events ?? [];
          const json = JSON.stringify(next);
          if (json === lastJson.current) return;
          lastJson.current = json;
          setEvents(next);
        })
        .catch(() => { /* card chup rahe, chat kabhi na ruke */ });
    };
    poll();
    const id = window.setInterval(poll, 2000);
    return () => {
      alive = false;
      window.clearInterval(id);
    };
  }, []);

  const nowSeconds = Date.now() / 1000;
  const visible = events.filter((ev) =>
    !vanished.has(ev.id)
    && nowSeconds - (ev.ts || 0) <= FRESH_SECONDS);

  // Terminal dikhte hi vanish timer: success 6s, fail 12s.
  useEffect(() => {
    for (const ev of visible) {
      if (ev.status !== "fixed" && ev.status !== "could_not_fix") {
        continue;
      }
      if (timers.current.has(ev.id)) continue;
      const wait = ev.status === "fixed"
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

  const hasActive = visible.some((e) => ACTIVE.includes(e.status));
  const hasApproval = visible.some(
    (e) => e.status === "needs_approval");
  const headline = hasActive
    ? "Fix bot: error pakda, fix kar raha hai"
    : hasApproval
      ? "Fix bot: approval chahiye hai"
      : visible[0].status === "fixed"
        ? "Fix bot: fix ho gaya ✅"
        : "Fix bot: fix nahi ho paya ❌";

  return (
    <div
      className="approval"
      role="status"
      aria-live="polite"
      aria-label="Fix bot status"
      style={{
        position: "fixed",
        // Forge popup (top:12) ke neeche — dono ek hi jagah par
        // text overlap karte the (Teji video 2026-12-17).
        top: 140,
        // left/right 0 + auto margin: har screen width par
        // centered aur viewport ke andar (translateX
        // centering animation se toot sakta tha).
        left: 0,
        right: 0,
        zIndex: 9998,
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
        </strong>
        <button
          type="button"
          className="ghost"
          aria-label={minimized ? "Fix bot card bada karo"
            : "Fix bot card chhota karo"}
          aria-expanded={!minimized}
          onClick={() => setMinimized((m) => !m)}
          style={{ padding: "2px 8px", lineHeight: 1 }}
        >
          {minimized ? "▾" : "▴"}
        </button>
      </div>

      {!minimized && visible.map((ev) => (
        <div key={ev.id} style={{ marginTop: 8 }}>
          <p className="note" style={{ margin: 0 }}>
            {ev.title ? <><strong>{ev.title}</strong><br /></> : null}
            {statusLine(ev)}
            {ev.step ? <><br />{ev.step}</> : null}
          </p>
          {ev.status === "needs_approval" && onOpenApprovals ? (
            <button
              type="button"
              className="ghost"
              onClick={onOpenApprovals}
              style={{ marginTop: 6, padding: "4px 10px" }}
            >
              Approvals kholo — wahan GO do
            </button>
          ) : null}
        </div>
      ))}
    </div>
  );
}
