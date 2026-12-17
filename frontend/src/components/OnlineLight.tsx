import { useEffect, useRef, useState } from "react";

/** Corner online light (Teji, 2026-12-17).
 *
 * Bottom-right corner me hamesha dikhne wali chhoti light — real
 * heartbeat, koi fake green nahi. Har 5s GET /api/health poll hota
 * hai (3s timeout, AbortController), jawab ka time (latency) bhi
 * naapa jata hai:
 *   green  — health ok + ollama_available + latency <= 1500ms
 *   yellow — jawab slow (>1500ms), ya ollama_available false,
 *            ya 1 poll fail (abhi pakka offline nahi)
 *   red    — 2 ya zyada lagatar poll fail / timeout
 * Pehla jawab aane se pehle yellow — online ka dawa bina saboot
 * ke nahi.
 *
 * Top-bar wala Local / Ollama-down pill (PR #253 ke baad ka) apni
 * jagah rehta hai; ye light usse alag hai — corner me har section
 * par dikhti hai. Existing "approval" class (card bg/border),
 * sirf light ke rang green/yellow/red inline (Teji ka order),
 * baaki colours/model untouched. z-index popups se neeche. */

type LightState = "green" | "yellow" | "red";

const POLL_MS = 5000;
const TIMEOUT_MS = 3000;
const SLOW_MS = 1500;

const LABEL: Record<LightState, string> = {
  green: "Online",
  yellow: "Slow hai",
  red: "Offline",
};

const TITLE: Record<LightState, string> = {
  green: "Online — Dot server aur Ollama dono jawab de rahe hain",
  yellow: "Slow hai — jawab der se aaya, ya Ollama down hai",
  red: "Offline — Dot server jawab nahi de raha",
};

// Sirf light ke rang (Teji order: green/red/yellow).
const DOT_COLOUR: Record<LightState, string> = {
  green: "#22c55e",
  yellow: "#eab308",
  red: "#ef4444",
};

export default function OnlineLight() {
  const [state, setState] = useState<LightState>("yellow");
  const fails = useRef(0);
  // Flicker fix (Teji video 2026-12-17): latency 1500ms threshold ke
  // aas-paas ghumti thi to light har 5s poll par Online/Slow flip
  // hoti thi aur poori screen fluctuate lagti thi. Slow-yellow aur
  // wapas green dono ke liye 2 lagatar same sample chahiye; akela
  // slow/fast sample flip nahi karega. Fail/red turant rehta hai
  // (2 fail pehle se hi debounce hai).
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
    if (debounced && confirmed.current && stateRef.current !== "red") {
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
        apply(fails.current >= 2 ? "red" : "yellow", false);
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
        // Composer ke upar, corner me.
        // Generating dock (Stop) + composer ke upar — pehle 110
        // par Stop button se takrata tha (video proof).
        bottom: 196,
        // Popups (forge 9999, menus 60) se neeche.
        zIndex: 30,
        display: "flex",
        alignItems: "center",
        justifyContent: "center",
        // Fixed width: Online/Slow hai/Offline label badalne par
        // pill ki width jump nahi karegi.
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
