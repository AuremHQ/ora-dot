import { useEffect, useState } from "react";
import {
  getConnectionStatus,
  setConnectionStatus,
  subscribeConnection,
  type ConnectionStatus,
} from "../api/connection";

// Lane C: phone par connection ki haalat hamesha dikhe — online
// par kuch nahi (shor nahi), slow/reconnecting/offline par saaf
// Hinglish pill. Colours untouched: purani pill classes hi hain
// (pill-offline = warn vars, pill-local = local vars).
const LABEL: Record<Exclude<ConnectionStatus, "online">, string> = {
  slow: "Connection slow hai…",
  reconnecting: "Dobara jud raha hai…",
  offline: "Dot se connection nahi hai",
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
