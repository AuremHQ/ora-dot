import { useCallback, useEffect, useRef, useState } from "react";
import { api, type MemoryItem } from "../api/client";
import CardShell from "./CardShell";

/** Memory as a chat card. Proposed items: Approve / Reject. Approved
 * items: Forget. Every action is one API call and a refresh; a second
 * click while one is running does nothing, so an item can't be
 * approved twice from here. The same approvals also sit in the
 * Approvals list (and its badge) — whichever door is used, the other
 * closes (server side). Text is shown as text, never as HTML. */
export default function MemoryCard() {
  const [items, setItems] = useState<MemoryItem[]>([]);
  const [state, setState] = useState<"loading" | "error" | "ready">("loading");
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState<number | null>(null);
  const busyRef = useRef(false);

  const load = useCallback(() => {
    api.memory
      .list()
      .then((d) => {
        setItems(d.memory);
        setState("ready");
      })
      .catch(() => setState("error"));
  }, []);
  useEffect(load, [load]);

  async function act(id: number, run: () => Promise<{ ok: boolean; error?: string }>) {
    if (busyRef.current) return;
    busyRef.current = true;
    setBusy(id);
    setNote("");
    try {
      const r = await run();
      if (!r.ok) setNote(r.error || "That did not work.");
    } catch {
      setNote("That did not work. Try again.");
    } finally {
      busyRef.current = false;
      setBusy(null);
      load();
    }
  }

  const empty = state === "ready" && items.length === 0;
  return (
    <CardShell
      title="Memory"
      line="What Dot remembers. Approve what it proposed, or forget what you no longer want."
      source="Memory (this PC)"
      state={state === "ready" && empty ? "empty" : state}
      errorText="Could not load memory."
      emptyText="Nothing remembered yet."
      onRetry={() => {
        setState("loading");
        load();
      }}
    >
      {note && <p className="note" role="status">{note}</p>}
      {items.length > 0 && (
        <ul>
          {items.map((m) => (
            <li key={m.id}>
              <strong>{m.key}</strong>{" "}
              <span className="tag">{m.status}</span>
              <div>{m.content}</div>
              <div className="actions" style={{ marginTop: 4 }}>
                {m.status === "proposed" ? (
                  <>
                    <button
                      type="button"
                      className="btn"
                      disabled={busy !== null}
                      onClick={() => act(m.id, () => api.memory.approve(m.id))}
                    >
                      Approve
                    </button>
                    <button
                      type="button"
                      className="btn"
                      disabled={busy !== null}
                      onClick={() => act(m.id, () => api.memory.remove(m.id))}
                    >
                      Reject
                    </button>
                  </>
                ) : (
                  <button
                    type="button"
                    className="btn"
                    disabled={busy !== null}
                    onClick={() => act(m.id, () => api.memory.remove(m.id))}
                  >
                    Forget
                  </button>
                )}
              </div>
            </li>
          ))}
        </ul>
      )}
    </CardShell>
  );
}
