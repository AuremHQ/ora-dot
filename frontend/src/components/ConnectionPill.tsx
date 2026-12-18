import { useEffect, useState } from "react";
import {
  getConnectionStatus,
  setConnectionStatus,
  subscribeConnection,
  type ConnectionStatus,
} from "../api/connection";

// Lane C: the connection state always shows on the phone —
// nothing when online (no noise), a clear English pill when
// slow/reconnecting/offline. Colours untouched: the old pill
// classes stay (pill-offline = warn vars, pill-local = local vars).
const LABEL: Record<Exclude<ConnectionStatus, "online">, string> = {
  slow: "Connection is slow…",
  reconnecting: "Reconnecting…",
  offline: "No connection to Dot",
};

export default function ConnectionPill() {
  const [status, setStatus] = useState<ConnectionStatus>(getConnectionStatus);

  useEffect(() => subscribeConnection(setStatus), []);
  useEffect(() => {
    const off = () => setConnectionStatus("offline");
    const on = () => setConnectionStatus("reconnecting");
    window.addEventListener("offline", off);
    window.addEventListener("online", on);
    return () => {
      window.removeEventListener("offline", off);
      window.removeEventListener("online", on);
    };
  }, []);

  if (status === "online") return null;
  return (
    <span
      className={status === "offline" ? "pill-offline" : "pill-local"}
      role="status"
      aria-live="polite"
      data-connection-status={status}
    >
      {LABEL[status]}
    </span>
  );
}
