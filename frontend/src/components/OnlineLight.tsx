import { useEffect, useState } from "react";
import {
  getConnectionStatus,
  startConnectionMonitor,
  subscribeConnection,
  type ConnectionStatus,
} from "../api/connection";

/** Corner connection pill — the ONE place connection status shows
 * (Teji 2026-12-18 11:21, "sbb kuch fix kro batter way se").
 *
 * Pehle teen jagah ek hi baat bolti thi: header pill (har fetch ka
 * sample), ye bottom pill (apna alag health poll), error banner —
 * alag-alag time par flip hote the, screen fluctuate karta tha.
 * Ab ek hi state machine hai (api/connection.ts): fetch samples,
 * health monitor aur browser online/offline sab usi ko feed karte
 * hain, hysteresis dono taraf hai, aur ye pill sirf display hai.
 * Header pill hata diya gaya; error banner sirf asli action-fail
 * par aata hai, connection status ke liye nahi.
 *
 * Fixed width + fixed position: label badalne par pill hilta nahi,
 * layout shift zero. .approval class nahi hai — uski card-expand
 * animation + neumorphism shadow pill ko right edge se bahar
 * dhakelti thi (screenshot 11:19, pill aadha kata tha). Colours
 * wahi: card bg, line border, warn left bar, dot green/yellow/red.
 * z-index popups se neeche. */

const LABEL: Record<ConnectionStatus, string> = {
  online: "Online",
  slow: "Slow",
  reconnecting: "Reconnecting",
  offline: "Offline",
};

const TITLE: Record<ConnectionStatus, string> = {
  online: "Online — the Dot server and Ollama are both replying",
  slow: "Slow — replies are coming late, or Ollama is down",
  reconnecting: "Reconnecting — waiting for Dot to reply again",
  offline: "Offline — the Dot server is not replying",
};

// Only the light's colours (Teji's order: green/red/yellow).
const DOT_COLOUR: Record<ConnectionStatus, string> = {
  online: "#22c55e",
  slow: "#eab308",
  reconnecting: "#eab308",
  offline: "#ef4444",
};

export default function OnlineLight() {
  const [status, setStatus] =
    useState<ConnectionStatus>(getConnectionStatus);

  useEffect(() => {
    const stop = startConnectionMonitor();
    const unsub = subscribeConnection(setStatus);
    return () => {
      unsub();
      stop();
    };
  }, []);

  return (
    <div
      role="status"
      aria-live="polite"
      aria-label={`Connection: ${LABEL[status]}`}
      data-state={status}
      data-connection-status={status}
      title={TITLE[status]}
      style={{
        position: "fixed",
        right: "max(12px, env(safe-area-inset-right))",
        maxWidth: "calc(100vw - 24px)",
        animation: "none",
        background: "var(--card)",
        border: "1px solid var(--line)",
        borderLeft: "3px solid var(--warn)",
        borderRadius: 8,
        // Above the composer, in the corner.
        // Above the Generating dock (Stop) + composer — at 110
        // before it collided with the Stop button (video proof).
        bottom: 196,
        // Below the popups (forge 9999, menus 60).
        zIndex: 30,
        display: "flex",
        alignItems: "center",
        justifyContent: "center",
        // Fixed width: label badalne par pill ki width jump nahi
        // karti (sabse lamba label "Reconnecting" bhi fit hai).
        width: 118,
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
          background: DOT_COLOUR[status],
          flex: "none",
        }}
      />
      {LABEL[status]}
    </div>
  );
}
