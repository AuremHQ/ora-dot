import { useEffect, useState } from "react";
import {
  getConnectionStatus,
  startConnectionMonitor,
  subscribeConnection,
  type ConnectionStatus,
} from "../api/connection";

/** Connection light only (Teji 2026-12-18 13:46, screenshot):
 * no Online/Offline text, no corner pill — just the light next
 * to the "Chat" title in the top-left header. The state still
 * comes from the one state machine (api/connection.ts) with
 * hysteresis both ways, so the light does not flap; this is
 * display only. The words live in the aria-label and title.
 * Colours unchanged: dot green/yellow/red. Fixed 10px size:
 * a status change can never shift the header layout. */

const LABEL: Record<ConnectionStatus, string> = {
  online: "Online",
  slow: "Slow",
  reconnecting: "Reconnecting",
  offline: "Offline",
};

const TITLE: Record<ConnectionStatus, string> = {
  online: "Online — the Dot server and Ollama are both replying",
  slow: "Slow — the reply came late, or Ollama is down",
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
    <span
      role="status"
      aria-live="polite"
      aria-label={`Connection: ${LABEL[status]}`}
      data-state={status}
      data-connection-status={status}
      title={TITLE[status]}
      style={{
        display: "inline-block",
        width: 10,
        height: 10,
        borderRadius: "50%",
        background: DOT_COLOUR[status],
        flex: "none",
      }}
    />
  );
}
