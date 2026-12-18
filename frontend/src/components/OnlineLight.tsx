import { useEffect, useRef, useState } from "react";

/** Corner online light (Teji, 2026-12-17).
 *
 * A small light always visible in the bottom-right corner — a
 * real heartbeat, no fake green. GET /api/health is polled every
 * 5s (8s timeout, AbortController), and the reply time (latency)
 * is measured too:
 *   green  — health ok + ollama_available + latency <= 2500ms
 *   yellow — reply slow (>2500ms), or ollama_available false,
 *            or 2 polls in a row failed (not surely offline yet)
 *   red    — 3 or more polls in a row failed / timed out
 * 1 single failure does not change the state, and going back from
 * red/yellow to green needs 2 ok polls in a row. Reason (2026-12-17
 * live probe): phone -> Helsinki VPS -> Tailscale DERP relay
 * -> PC chain latency is usually 600-1800ms, sometimes over 3s,
 * while Dot itself replies on loopback in 4-30ms. With the old
 * 1500ms slow / 3000ms timeout / 1-fail-yellow the light flapped
 * green/yellow/red without the server being down. Yellow before
 * the first reply arrives — no claim of online without proof.
 *
 * The top-bar Local / Ollama-down pill (from after PR #253) stays
 * in its place; this light is separate from it — it shows in the
 * corner on every section. Existing "approval" class (card
 * bg/border), only the light's colours green/yellow/red inline
 * (Teji's order), other colours/model untouched. z-index below
 * the popups. */

type LightState = "green" | "yellow" | "red";

const POLL_MS = 5000;
const TIMEOUT_MS = 8000;
const SLOW_MS = 2500;

const LABEL: Record<LightState, string> = {
  green: "Online",
  yellow: "Slow",
  red: "Offline",
};

const TITLE: Record<LightState, string> = {
  green: "Online — the Dot server and Ollama are both replying",
  yellow: "Slow — the reply came late, or Ollama is down",
  red: "Offline — the Dot server is not replying",
};

// Only the light's colours (Teji's order: green/red/yellow).
const DOT_COLOUR: Record<LightState, string> = {
  green: "#22c55e",
  yellow: "#eab308",
  red: "#ef4444",
};

export default function OnlineLight() {
  const [state, setState] = useState<LightState>("yellow");
  const fails = useRef(0);
  // Flicker fix (Teji video 2026-12-17): when latency hovered
  // around the threshold the light flipped Online/Slow on every 5s
  // poll and the whole screen looked like it was fluctuating. Both
  // slow-yellow and back-to-green need 2 same samples in a row; a
  // single slow/fast sample will not flip it. Failure is debounced
  // too: 1 fail keeps the state, 2 fails yellow, 3+ fails red — one
  // hiccup in the relay chain is not proof of offline.
  const stateRef = useRef<LightState>("yellow");
  const confirmed = useRef(false);
  const pending = useRef<{ state: LightState; count: number } | null>(
    null,
  );

  const apply = (next: LightState, debounced: boolean) => {
    if (next === stateRef.current) {
      pending.current = null;
      confirmed.current = true;
      return;
    }
    if (debounced && confirmed.current) {
      const count =
        pending.current?.state === next
          ? pending.current.count + 1
          : 1;
      if (count < 2) {
        pending.current = { state: next, count };
        return;
      }
    }
    pending.current = null;
    confirmed.current = true;
    stateRef.current = next;
    setState(next);
  };

  useEffect(() => {
    let alive = true;

    const poll = async () => {
      const controller = new AbortController();
      const timer = window.setTimeout(
        () => controller.abort(),
        TIMEOUT_MS,
      );
      const started = Date.now();
      try {
        const r = await fetch("/api/health", {
          signal: controller.signal,
        });
        if (!r.ok) throw new Error(`HTTP ${r.status}`);
        const data = (await r.json()) as {
          status?: string;
          ollama_available?: boolean;
        };
        if (data.status !== "ok") throw new Error("health not ok");
        const latency = Date.now() - started;
        fails.current = 0;
        if (!alive) return;
        apply(
          data.ollama_available && latency <= SLOW_MS
            ? "green"
            : "yellow",
          true,
        );
      } catch {
        fails.current += 1;
        if (!alive) return;
        // 1 fail: keep the state as it is (break the pending
        // slow/green sample too — the in-a-row count broke).
        // 2 fail: yellow. 3+ fail: red.
        pending.current = null;
        if (fails.current === 1) return;
        apply(fails.current >= 3 ? "red" : "yellow", false);
      } finally {
        window.clearTimeout(timer);
      }
    };

    void poll();
    const id = window.setInterval(() => void poll(), POLL_MS);
    return () => {
      alive = false;
      window.clearInterval(id);
    };
  }, []);

  return (
    <div
      className="approval"
      role="status"
      aria-live="polite"
      aria-label={`Connection: ${LABEL[state]}`}
      data-state={state}
      title={TITLE[state]}
      style={{
        position: "fixed",
        right: 12,
        // Above the composer, in the corner.
        // Above the Generating dock (Stop) + composer — at 110
        // before it collided with the Stop button (video proof).
        bottom: 196,
        // Below the popups (forge 9999, menus 60).
        zIndex: 30,
        display: "flex",
        alignItems: "center",
        justifyContent: "center",
        // Fixed width: when the Online/Slow/Offline label changes
        // the pill's width will not jump.
        width: 96,
        boxSizing: "border-box",
        pointerEvents: "none",
        contain: "layout paint",
        gap: 6,
        padding: "4px 10px",
        margin: 0,
        fontSize: 12,
        fontWeight: 600,
        whiteSpace: "nowrap",
      }}
    >
      <span
        aria-hidden="true"
        style={{
          width: 10,
          height: 10,
          borderRadius: "50%",
          background: DOT_COLOUR[state],
          flex: "none",
        }}
      />
      {LABEL[state]}
    </div>
  );
}
